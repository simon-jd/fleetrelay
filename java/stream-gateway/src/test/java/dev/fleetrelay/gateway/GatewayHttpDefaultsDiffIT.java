package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.GoBinaries;
import dev.fleetrelay.testsupport.RedisFixture;
import java.io.IOException;
import java.net.InetAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.util.ArrayList;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;

/**
 * Raw-socket comparison of the Go stream-gateway and the Java gateway on the HTTP defaults in inventory row
 * tomcat-defaults-gateway. Kept deviations: a head larger than 64 KiB (AM11, {@link #PIN_HEAD_65537},
 * {@link #PIN_HEAD_1048576}), the close after a 503 on a keep-alive connection (Tomcat's fixed rule, D-HTTP-2,
 * {@link #PIN_READYZ_503}), and two chunked-body cases (D-10): a 1-digit chunk-size line of 4094 bytes, which Go
 * accepts and control-api's extension limit rejects ({@link #PIN_CHUNK_EXT_4094}), and a chunk-size line cut off by
 * the client's half-close ({@link #PIN_CHUNK_EXT_4096}).
 * {@code fleetrelay.http.phase2=true} is the phase-2 connector and filter (Boot's error page and the multipart resolver
 * stay on), and the negative control must see that configuration differ.
 *
 * <p>The Go binary, the Java gateway and the Java gateway on the phase-2 switch run at the same time, so the
 * {@link HttpDefaultsProbe#IDLE_MS} idle and read-timeout measurement waits once for all three. A stub control-api
 * answers the gateways' {@code GET /readyz}: ready for the main cases, then unavailable for the {@code -503} cases.
 */
@Timeout(600)
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class GatewayHttpDefaultsDiffIT {

    /**
     * Java reply to a request head of 65537 bytes, one byte over the 64 KiB limit (AM11): the raw bytes with the
     * {@code Date} line removed, base64. Boot's error valve omits the exception report and the server version.
     * check.py decodes this constant.
     */
    static final String PIN_HEAD_65537 = "SFRUUC8xLjEgNDAwIA0KQ29udGVudC1UeXBlOiB0ZXh0L2h0bWw7Y2hhcnNldD11dGYtOA0KQ29udGVudC1MYW5ndWFnZTogZW4NCkNvbnRlbnQtTGVuZ3RoOiA0MzUNCkNvbm5lY3Rpb246IGNsb3NlDQoNCjwhZG9jdHlwZSBodG1sPjxodG1sIGxhbmc9ImVuIj48aGVhZD48dGl0bGU+SFRUUCBTdGF0dXMgNDAwIOKAkyBCYWQgUmVxdWVzdDwvdGl0bGU+PHN0eWxlIHR5cGU9InRleHQvY3NzIj5ib2R5IHtmb250LWZhbWlseTpUYWhvbWEsQXJpYWwsc2Fucy1zZXJpZjt9IGgxLCBoMiwgaDMsIGIge2NvbG9yOndoaXRlO2JhY2tncm91bmQtY29sb3I6IzUyNUQ3Njt9IGgxIHtmb250LXNpemU6MjJweDt9IGgyIHtmb250LXNpemU6MTZweDt9IGgzIHtmb250LXNpemU6MTRweDt9IHAge2ZvbnQtc2l6ZToxMnB4O30gYSB7Y29sb3I6YmxhY2s7fSAubGluZSB7aGVpZ2h0OjFweDtiYWNrZ3JvdW5kLWNvbG9yOiM1MjVENzY7Ym9yZGVyOm5vbmU7fTwvc3R5bGU+PC9oZWFkPjxib2R5PjxoMT5IVFRQIFN0YXR1cyA0MDAg4oCTIEJhZCBSZXF1ZXN0PC9oMT48L2JvZHk+PC9odG1sPg==";

    /** Java reply to a 1 MiB request head, encoded as {@link #PIN_HEAD_65537}. */
    static final String PIN_HEAD_1048576 = "SFRUUC8xLjEgNDAwIA0KQ29udGVudC1UeXBlOiB0ZXh0L2h0bWw7Y2hhcnNldD11dGYtOA0KQ29udGVudC1MYW5ndWFnZTogZW4NCkNvbnRlbnQtTGVuZ3RoOiA0MzUNCkNvbm5lY3Rpb246IGNsb3NlDQoNCjwhZG9jdHlwZSBodG1sPjxodG1sIGxhbmc9ImVuIj48aGVhZD48dGl0bGU+SFRUUCBTdGF0dXMgNDAwIOKAkyBCYWQgUmVxdWVzdDwvdGl0bGU+PHN0eWxlIHR5cGU9InRleHQvY3NzIj5ib2R5IHtmb250LWZhbWlseTpUYWhvbWEsQXJpYWwsc2Fucy1zZXJpZjt9IGgxLCBoMiwgaDMsIGIge2NvbG9yOndoaXRlO2JhY2tncm91bmQtY29sb3I6IzUyNUQ3Njt9IGgxIHtmb250LXNpemU6MjJweDt9IGgyIHtmb250LXNpemU6MTZweDt9IGgzIHtmb250LXNpemU6MTRweDt9IHAge2ZvbnQtc2l6ZToxMnB4O30gYSB7Y29sb3I6YmxhY2s7fSAubGluZSB7aGVpZ2h0OjFweDtiYWNrZ3JvdW5kLWNvbG9yOiM1MjVENzY7Ym9yZGVyOm5vbmU7fTwvc3R5bGU+PC9oZWFkPjxib2R5PjxoMT5IVFRQIFN0YXR1cyA0MDAg4oCTIEJhZCBSZXF1ZXN0PC9oMT48L2JvZHk+PC9odG1sPg==";

    /**
     * Java reply to a keep-alive {@code GET /readyz} while control-api is unavailable, encoded as
     * {@link #PIN_HEAD_65537}. Go answers the same 503 and keeps the connection; Tomcat adds {@code Connection: close}
     * and closes after 400, 408, 411, 413, 414, 500, 501 and 503 ({@code Http11Processor.statusDropsConnection}).
     */
    static final String PIN_READYZ_503 = "SFRUUC8xLjEgNTAzIA0KWC1Db250ZW50LVR5cGUtT3B0aW9uczogbm9zbmlmZg0KQ29udGVudC1UeXBlOiB0ZXh0L3BsYWluOyBjaGFyc2V0PXV0Zi04DQpDb250ZW50LUxlbmd0aDogMTINCkNvbm5lY3Rpb246IGNsb3NlDQoNCnVuYXZhaWxhYmxlCg==";

    /**
     * Java reply to a chunked body that is a 4096-byte chunk-size line without a line end, after which the client
     * half-closes, encoded as {@link #PIN_HEAD_65537}. Go answers the route's 404 with {@code Connection: close}. On
     * Java the drain of the unread body reaches the end of the stream inside the chunk-size line and Tomcat answers its
     * own 400 page (D-10, the malformed chunked body). The extension limit plays no part: the reply is the same with
     * Tomcat's default limit of 8192, so {@link #PIN_CHUNK_EXT_4094} is what guards the limit.
     */
    /**
     * Java reply to a pipelined chunked body whose chunk-size line is {@code 1;e=} and a token value, 4094 bytes before
     * the CRLF, encoded as {@link #PIN_HEAD_65537}. Go reads lines of up to 4094 bytes plus CRLF, answers the route's
     * 404 and serves the next request. Tomcat counts the extension from the {@code ;}, 4093 bytes here, over
     * control-api's limit of 4092 ({@code GoTomcatDefaults.MAX_EXTENSION_SIZE}, D-10), and answers its 400 page with
     * {@code Connection: close}. With Tomcat's default limit of 8192 (the phase-2 configuration) Java matches Go.
     */
    static final String PIN_CHUNK_EXT_4094 = "SFRUUC8xLjEgNDAwIA0KWC1Db250ZW50LVR5cGUtT3B0aW9uczogbm9zbmlmZg0KQ29udGVudC1UeXBlOiB0ZXh0L2h0bWw7Y2hhcnNldD11dGYtOA0KQ29udGVudC1MYW5ndWFnZTogZW4NCkNvbnRlbnQtTGVuZ3RoOiA0MzUNCkNvbm5lY3Rpb246IGNsb3NlDQoNCjwhZG9jdHlwZSBodG1sPjxodG1sIGxhbmc9ImVuIj48aGVhZD48dGl0bGU+SFRUUCBTdGF0dXMgNDAwIOKAkyBCYWQgUmVxdWVzdDwvdGl0bGU+PHN0eWxlIHR5cGU9InRleHQvY3NzIj5ib2R5IHtmb250LWZhbWlseTpUYWhvbWEsQXJpYWwsc2Fucy1zZXJpZjt9IGgxLCBoMiwgaDMsIGIge2NvbG9yOndoaXRlO2JhY2tncm91bmQtY29sb3I6IzUyNUQ3Njt9IGgxIHtmb250LXNpemU6MjJweDt9IGgyIHtmb250LXNpemU6MTZweDt9IGgzIHtmb250LXNpemU6MTRweDt9IHAge2ZvbnQtc2l6ZToxMnB4O30gYSB7Y29sb3I6YmxhY2s7fSAubGluZSB7aGVpZ2h0OjFweDtiYWNrZ3JvdW5kLWNvbG9yOiM1MjVENzY7Ym9yZGVyOm5vbmU7fTwvc3R5bGU+PC9oZWFkPjxib2R5PjxoMT5IVFRQIFN0YXR1cyA0MDAg4oCTIEJhZCBSZXF1ZXN0PC9oMT48L2JvZHk+PC9odG1sPg==";

    static final String PIN_CHUNK_EXT_4096 = "SFRUUC8xLjEgNDAwIA0KWC1Db250ZW50LVR5cGUtT3B0aW9uczogbm9zbmlmZg0KQ29udGVudC1UeXBlOiB0ZXh0L2h0bWw7Y2hhcnNldD11dGYtOA0KQ29udGVudC1MYW5ndWFnZTogZW4NCkNvbnRlbnQtTGVuZ3RoOiA0MzUNCkNvbm5lY3Rpb246IGNsb3NlDQoNCjwhZG9jdHlwZSBodG1sPjxodG1sIGxhbmc9ImVuIj48aGVhZD48dGl0bGU+SFRUUCBTdGF0dXMgNDAwIOKAkyBCYWQgUmVxdWVzdDwvdGl0bGU+PHN0eWxlIHR5cGU9InRleHQvY3NzIj5ib2R5IHtmb250LWZhbWlseTpUYWhvbWEsQXJpYWwsc2Fucy1zZXJpZjt9IGgxLCBoMiwgaDMsIGIge2NvbG9yOndoaXRlO2JhY2tncm91bmQtY29sb3I6IzUyNUQ3Njt9IGgxIHtmb250LXNpemU6MjJweDt9IGgyIHtmb250LXNpemU6MTZweDt9IGgzIHtmb250LXNpemU6MTRweDt9IHAge2ZvbnQtc2l6ZToxMnB4O30gYSB7Y29sb3I6YmxhY2s7fSAubGluZSB7aGVpZ2h0OjFweDtiYWNrZ3JvdW5kLWNvbG9yOiM1MjVENzY7Ym9yZGVyOm5vbmU7fTwvc3R5bGU+PC9oZWFkPjxib2R5PjxoMT5IVFRQIFN0YXR1cyA0MDAg4oCTIEJhZCBSZXF1ZXN0PC9oMT48L2JvZHk+PC9odG1sPg==";

    private static final Map<String, String> KEPT = Map.of(
            "head-65537", PIN_HEAD_65537,
            "head-1048576", PIN_HEAD_1048576,
            "chunk-ext-4094", PIN_CHUNK_EXT_4094,
            "chunk-ext-4096", PIN_CHUNK_EXT_4096,
            "keepalive-readyz-503", PIN_READYZ_503);

    private static final String PHASE2_OPTS = "-Dfleetrelay.http.phase2=true"
            + " -Dlogback.configurationFile=logback-phase2.xml -Dlogging.config=classpath:logback-phase2.xml";

    /** Tomcat's default extension limit (8192) on the phase-2 switch accepts this line as Go does. */
    private static final List<String> PHASE2_MUST_MATCH = List.of("chunk-ext-4094");

    private static final List<String> PHASE2_MUST_DIFFER = List.of(
            "head-404", "head-healthz", "head-8193", "headers-101", "keepalive-101",
            "expect-404", "unread-404-large", "target-path-lt",
            "idle-fresh-62s", "idle-keepalive-62s", "stall-62s", "head-65537", "chunk-ext-4096");

    private RedisFixture redis;
    private ControlStub control;
    private Path launcher;
    private Map<String, HttpDefaultsProbe.Reply> goReplies;
    private Map<String, HttpDefaultsProbe.Reply> finalReplies;
    private Map<String, HttpDefaultsProbe.Reply> phase2Replies;
    private byte[] goStdout = new byte[0];
    private byte[] finalStdout = new byte[0];
    private byte[] phase2Stdout = new byte[0];

    @BeforeAll
    void capture() throws Exception {
        redis = RedisFixture.open();
        control = ControlStub.start();
        launcher = launcher();
        int goPort = FreePort.ephemeral();
        int finalPort = FreePort.ephemeral();
        int phase2Port = FreePort.ephemeral();
        List<Child> children = new ArrayList<>();
        try {
            Child go = start(GoBinaries.resolve().resolve("stream-gateway"), env(goPort), null);
            children.add(go);
            Child fin = start(launcher, env(finalPort), null);
            children.add(fin);
            Child phase2 = start(launcher, env(phase2Port), PHASE2_OPTS);
            children.add(phase2);
            awaitHealth(go, goPort);
            awaitHealth(fin, finalPort);
            awaitHealth(phase2, phase2Port);
            HttpDefaultsProbe.Idle goIdle = HttpDefaultsProbe.openIdle(goPort);
            HttpDefaultsProbe.Idle finalIdle = HttpDefaultsProbe.openIdle(finalPort);
            HttpDefaultsProbe.Idle phase2Idle = HttpDefaultsProbe.openIdle(phase2Port);
            control.ready(true);
            goReplies = new LinkedHashMap<>(HttpDefaultsProbe.run(goPort, cases()));
            finalReplies = new LinkedHashMap<>(HttpDefaultsProbe.run(finalPort, cases()));
            phase2Replies = new LinkedHashMap<>(HttpDefaultsProbe.run(phase2Port, cases()));
            control.ready(false);
            goReplies.putAll(HttpDefaultsProbe.run(goPort, unavailableCases()));
            finalReplies.putAll(HttpDefaultsProbe.run(finalPort, unavailableCases()));
            phase2Replies.putAll(HttpDefaultsProbe.run(phase2Port, unavailableCases()));
            control.ready(true);
            goReplies.putAll(HttpDefaultsProbe.finishIdle(goIdle));
            finalReplies.putAll(HttpDefaultsProbe.finishIdle(finalIdle));
            phase2Replies.putAll(HttpDefaultsProbe.finishIdle(phase2Idle));
            goStdout = go.stdout();
            finalStdout = fin.stdout();
            phase2Stdout = phase2.stdout();
        } finally {
            for (Child child : children) {
                child.stop();
            }
        }
        save("go", goReplies, goStdout);
        save("java-final", finalReplies, finalStdout);
        save("java-phase2", phase2Replies, phase2Stdout);
    }

    @AfterAll
    void stopFixtures() {
        if (control != null) {
            control.stop();
        }
        if (redis != null) {
            redis.close();
        }
    }

    @Test
    void javaMatchesGoExceptTheKeptHead() throws Exception {
        assertFalse(framework(goStdout), "go stdout has a framework line");
        assertFalse(framework(finalStdout), "java stdout has a framework line\n" + preview(finalStdout));
        List<String> mismatches = new ArrayList<>();
        for (String name : names()) {
            HttpDefaultsProbe.Reply left = goReplies.get(name);
            HttpDefaultsProbe.Reply right = finalReplies.get(name);
            if (KEPT.containsKey(name)) {
                try {
                    assertKept(name, left, right);
                } catch (AssertionError e) {
                    mismatches.add(name + " " + e.getMessage());
                }
                continue;
            }
            if (!HttpDefaultsProbe.same(left, right)) {
                mismatches.add(name + "\n  go    " + HttpDefaultsProbe.signature(left) + "\n  java  "
                        + HttpDefaultsProbe.signature(right));
                dump(name, left, right);
            }
        }
        assertTrue(mismatches.isEmpty(), String.join("\n", mismatches));
    }

    @Test
    void phase2ConfigurationDiffers() {
        List<String> differed = new ArrayList<>();
        List<String> same = new ArrayList<>();
        for (String name : names()) {
            if (HttpDefaultsProbe.same(goReplies.get(name), phase2Replies.get(name))) {
                same.add(name);
            } else {
                differed.add(name);
            }
        }
        if (framework(phase2Stdout) && !framework(goStdout)) {
            differed.add("stdout");
        } else {
            same.add("stdout");
        }
        List<String> missing = new ArrayList<>();
        for (String name : PHASE2_MUST_DIFFER) {
            if (!differed.contains(name)) {
                missing.add(name);
            }
        }
        if (!differed.contains("stdout")) {
            missing.add("stdout");
        }
        assertTrue(missing.isEmpty(), "phase-2 did not differ on " + missing + "\ndiffered " + differed
                + "\nsame " + same + "\nstdout:\n" + preview(phase2Stdout));
        List<String> unexpected = new ArrayList<>();
        for (String name : PHASE2_MUST_MATCH) {
            if (!same.contains(name)) {
                unexpected.add(name + "\n  go      " + HttpDefaultsProbe.signature(goReplies.get(name))
                        + "\n  phase-2 " + HttpDefaultsProbe.signature(phase2Replies.get(name)));
            }
        }
        assertTrue(unexpected.isEmpty(), "phase-2 differed from Go on " + unexpected);
    }

    /** Every measured name: the request cases, the cases with control-api unavailable, then the idle sockets. */
    private static List<String> names() {
        List<String> names = new ArrayList<>();
        for (HttpDefaultsProbe.Case one : cases()) {
            names.add(one.name());
        }
        for (HttpDefaultsProbe.Case one : unavailableCases()) {
            names.add(one.name());
        }
        names.addAll(HttpDefaultsProbe.IDLE_NAMES);
        return names;
    }

    /** {@code /readyz} while the stub control-api answers 503: both gateways answer 503 {@code unavailable}. */
    private static List<HttpDefaultsProbe.Case> unavailableCases() {
        return List.of(
                new HttpDefaultsProbe.Case("keepalive-readyz-503", HttpDefaultsProbe.request("GET /readyz HTTP/1.1",
                        "Host: localhost"), HttpDefaultsProbe.Mode.PIPELINE),
                std("close-readyz-503", HttpDefaultsProbe.request("GET /readyz HTTP/1.1",
                        "Host: localhost", "Connection: close")));
    }

    /**
     * {@code head-65537}, {@code head-1048576}: above the 64 KiB head (AM11) Java answers 400 and Go answers 200.
     * {@code chunk-ext-4094}: Go answers the route's 404, keeps the connection and serves the next request; Java
     * answers Tomcat's 400 page and closes (D-10, the extension limit).
     * {@code chunk-ext-4096}: both close; Go sends the route's 404, Java Tomcat's 400 page (D-10, the cut-off body).
     * {@code keepalive-readyz-503}: both answer 503 with the same body; Go keeps the connection and serves the next
     * request, Java closes. Each pin is Java's raw reply with the {@code Date} line removed.
     */
    private static void assertKept(String name, HttpDefaultsProbe.Reply go, HttpDefaultsProbe.Reply javaReply)
            throws IOException {
        if (name.startsWith("head-")) {
            assertEquals(200, go.status(), HttpDefaultsProbe.signature(go));
            assertEquals(400, javaReply.status(), HttpDefaultsProbe.signature(javaReply));
        } else if (name.equals("chunk-ext-4094")) {
            assertEquals(404, go.status(), HttpDefaultsProbe.signature(go));
            assertFalse(go.closed(), HttpDefaultsProbe.signature(go));
            assertEquals(200, go.follow(), HttpDefaultsProbe.signature(go));
            assertEquals(400, javaReply.status(), HttpDefaultsProbe.signature(javaReply));
        } else if (name.startsWith("chunk-ext-")) {
            assertEquals(404, go.status(), HttpDefaultsProbe.signature(go));
            assertTrue(go.closed(), HttpDefaultsProbe.signature(go));
            assertEquals(400, javaReply.status(), HttpDefaultsProbe.signature(javaReply));
        } else {
            assertEquals(503, go.status(), HttpDefaultsProbe.signature(go));
            assertFalse(go.closed(), HttpDefaultsProbe.signature(go));
            assertEquals(200, go.follow(), HttpDefaultsProbe.signature(go));
            assertEquals(503, javaReply.status(), HttpDefaultsProbe.signature(javaReply));
            assertArrayEquals(go.body(), javaReply.body());
        }
        assertTrue(javaReply.closed(), HttpDefaultsProbe.signature(javaReply));
        byte[] norm = HttpDefaultsProbe.normalize(javaReply.raw());
        Path dir = repoRoot().resolve("build/p3-10-http-defaults/pins");
        Files.createDirectories(dir);
        Files.writeString(dir.resolve("gateway-" + name + ".b64"), Base64.getEncoder().encodeToString(norm));
        assertArrayEquals(Base64.getDecoder().decode(KEPT.get(name)), norm, name + " differs from its pin");
    }

    /** Answers {@code GET /readyz} with 200 {@code {"status":"ok"}} or 503, like control-api ready or not. */
    private static final class ControlStub {
        private final com.sun.net.httpserver.HttpServer server;
        private final java.util.concurrent.atomic.AtomicBoolean ready = new java.util.concurrent.atomic.AtomicBoolean();

        private ControlStub(com.sun.net.httpserver.HttpServer server) {
            this.server = server;
        }

        static ControlStub start() throws IOException {
            com.sun.net.httpserver.HttpServer server = com.sun.net.httpserver.HttpServer.create(
                    new java.net.InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
            ControlStub stub = new ControlStub(server);
            server.createContext("/readyz", exchange -> {
                byte[] body = stub.ready.get()
                        ? "{\"status\":\"ok\"}".getBytes(StandardCharsets.UTF_8)
                        : "{\"error\":\"unavailable\"}".getBytes(StandardCharsets.UTF_8);
                exchange.getResponseHeaders().set("Content-Type", "application/json");
                exchange.sendResponseHeaders(stub.ready.get() ? 200 : 503, body.length);
                exchange.getResponseBody().write(body);
                exchange.close();
            });
            server.setExecutor(java.util.concurrent.Executors.newVirtualThreadPerTaskExecutor());
            server.start();
            return stub;
        }

        void ready(boolean value) {
            ready.set(value);
        }

        String url() {
            return "http://127.0.0.1:" + server.getAddress().getPort();
        }

        void stop() {
            server.stop(0);
        }
    }

    private void save(String side, Map<String, HttpDefaultsProbe.Reply> replies, byte[] stdout) throws IOException {
        Path root = captureRoot();
        if (root == null) {
            return;
        }
        Path dir = root.resolve("gateway").resolve(side);
        byte[] published = redactStdout(stdout);
        rejectLocal(published);
        for (HttpDefaultsProbe.Reply reply : replies.values()) {
            if (reply.failure() == null) {
                rejectLocal(reply.raw());
            }
        }
        HttpDefaultsProbe.save(dir, replies);
        Files.write(dir.resolve("stdout.txt"), published);
    }

    /**
     * Phase-2 stdout is Boot's console log, and that log names the jar. The published copy replaces the account
     * name, the host name and a home directory with fixed tokens. The HTTP replies are not rewritten.
     */
    private static byte[] redactStdout(byte[] stdout) throws IOException {
        String text = new String(stdout, StandardCharsets.UTF_8);
        String user = System.getProperty("user.name", "");
        if (!user.isBlank()) {
            text = text.replace("/home/" + user, "~");
            text = text.replace(user, "<user>");
        }
        String host = InetAddress.getLocalHost().getHostName();
        if (host != null && !host.isBlank() && !host.equalsIgnoreCase("localhost")) {
            text = text.replace(host, "<host>");
        }
        // The jar path that remains after the home directory is replaced is still local.
        text = text.replaceAll("~[^\\s)]+", "~");
        return text.getBytes(StandardCharsets.UTF_8);
    }

    private static void rejectLocal(byte[] bytes) throws IOException {
        String text = new String(bytes, StandardCharsets.ISO_8859_1).toLowerCase(Locale.ROOT);
        String user = System.getProperty("user.name", "");
        String host = InetAddress.getLocalHost().getHostName();
        if (!user.isBlank() && text.contains(user.toLowerCase(Locale.ROOT))) {
            throw new IllegalStateException("capture contains the account name");
        }
        if (host != null && !host.isBlank() && !host.equalsIgnoreCase("localhost")
                && text.contains(host.toLowerCase(Locale.ROOT))) {
            throw new IllegalStateException("capture contains the host name");
        }
        if (text.contains("/home/")) {
            throw new IllegalStateException("capture contains a home path");
        }
    }

    private static Path captureRoot() {
        String prop = System.getProperty("fleetrelay.http.capture", "");
        if (prop.isBlank()) {
            return null;
        }
        Path path = Path.of(prop);
        if (!path.isAbsolute()) {
            path = repoRoot().resolve(path);
        }
        return path;
    }

    private static Path repoRoot() {
        Path dir = Path.of("").toAbsolutePath();
        while (dir != null && !Files.isRegularFile(dir.resolve("go.mod"))) {
            dir = dir.getParent();
        }
        if (dir == null) {
            throw new IllegalStateException("repository root not found");
        }
        return dir;
    }

    private static void dump(String name, HttpDefaultsProbe.Reply go, HttpDefaultsProbe.Reply java) throws IOException {
        Path dir = repoRoot().resolve("build/p3-10-http-defaults/mismatch");
        Files.createDirectories(dir);
        Files.write(dir.resolve("gw-" + name + ".bin"), go.raw());
        Files.write(dir.resolve("gw-" + name + ".java"), java.raw());
    }

    private static boolean framework(byte[] stdout) {
        String text = new String(stdout, StandardCharsets.UTF_8).toLowerCase(Locale.ROOT);
        return text.contains("springframework") || text.contains("catalina") || text.contains("tomcat")
                || text.contains("hikari") || text.contains("lettuce") || text.contains("protocolhandler")
                || text.contains("fleetrelay-pg");
    }

    private static String preview(byte[] stdout) {
        String text = new String(stdout, StandardCharsets.UTF_8);
        return text.length() <= 1500 ? text : text.substring(text.length() - 1500);
    }

    private Map<String, String> env(int port) throws IOException {
        Map<String, String> env = new LinkedHashMap<>();
        env.put("GATEWAY_ID", "gwh" + UUID.randomUUID().toString().replace("-", "").substring(0, 8));
        env.put("REDIS_ADDR", redis.address);
        env.put("HTTP_ADDR", "127.0.0.1:" + port);
        env.put("GRPC_ADDR", "127.0.0.1:" + FreePort.ephemeral());
        env.put("CONTROL_API_URL", control.url());
        env.put("INTERNAL_SHARED_TOKEN", "dev-internal-only");
        env.put("DEV_OPERATOR_TOKEN", "dev-operator-token");
        env.put("DEV_VIEWER_TOKEN", "dev-viewer-token");
        env.put("TZ", "UTC");
        return env;
    }

    private static Path launcher() throws IOException {
        Path javaBin = Path.of(System.getProperty("java.home"), "bin", "java");
        Path jar = Path.of("target", "stream-gateway.jar").toAbsolutePath();
        Path script = Path.of("target", "http-defaults-launch.sh").toAbsolutePath();
        Files.writeString(script, "#!/bin/sh\nexec '" + javaBin + "' "
                + dev.fleetrelay.gateway.support.ThreadModelOpts.shellWord()
                + "${FLEETRELAY_JAVA_OPTS-} -jar '" + jar + "'\n");
        Files.setPosixFilePermissions(script, Set.of(
                PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE, PosixFilePermission.OWNER_EXECUTE));
        return script;
    }

    private static void awaitHealth(Child child, int port) throws Exception {
        long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(40);
        String last = "no reply";
        while (System.nanoTime() < end) {
            if (!child.process.isAlive()) {
                throw new IllegalStateException("exited " + child.exit() + "\n" + preview(child.stderr()));
            }
            try {
                HttpDefaultsProbe.Reply reply = HttpDefaultsProbe.run(port, List.of(
                        new HttpDefaultsProbe.Case("health", HttpDefaultsProbe.request("GET /healthz HTTP/1.1",
                                "Host: localhost", "Connection: close"), HttpDefaultsProbe.Mode.STANDARD)))
                        .get("health");
                if (reply.status() == 200) {
                    return;
                }
                last = HttpDefaultsProbe.signature(reply);
            } catch (RuntimeException e) {
                last = e.getMessage();
            }
            Thread.sleep(50);
        }
        throw new IllegalStateException("healthz not ready (" + last + ")\n" + preview(child.stderr())
                + "\n" + preview(child.stdout()));
    }

    private static Child start(Path binary, Map<String, String> env, String javaOpts) throws IOException {
        Path dir = Path.of("target", "http-defaults");
        Files.createDirectories(dir);
        Path out = dir.resolve(UUID.randomUUID() + ".out");
        Path err = dir.resolve(UUID.randomUUID() + ".err");
        ProcessBuilder builder = new ProcessBuilder("setsid", binary.toAbsolutePath().toString());
        builder.environment().putAll(env);
        if (javaOpts != null) {
            builder.environment().put("FLEETRELAY_JAVA_OPTS", javaOpts);
        }
        builder.redirectOutput(out.toFile());
        builder.redirectError(err.toFile());
        return new Child(builder.start(), out, err);
    }

    private static List<HttpDefaultsProbe.Case> cases() {
        List<HttpDefaultsProbe.Case> cases = new ArrayList<>();
        cases.add(std("head-404", HttpDefaultsProbe.request("HEAD /no-such-http-defaults HTTP/1.1",
                "Host: localhost", "Connection: close")));
        cases.add(std("head-healthz", HttpDefaultsProbe.request("HEAD /healthz HTTP/1.1",
                "Host: localhost", "Connection: close")));
        cases.add(std("post-405", HttpDefaultsProbe.request("POST /healthz HTTP/1.1",
                "Host: localhost", "Content-Length: 0", "Connection: close")));
        cases.add(std("close-healthz", HttpDefaultsProbe.request("GET /healthz HTTP/1.1",
                "Host: localhost", "Connection: close")));
        // The other documented routes: Prometheus scrapes /metrics, health checkers poll /readyz.
        for (String route : List.of("readyz", "metrics")) {
            cases.add(new HttpDefaultsProbe.Case("keepalive-" + route, HttpDefaultsProbe.request(
                    "GET /" + route + " HTTP/1.1", "Host: localhost"), HttpDefaultsProbe.Mode.PIPELINE));
            cases.add(std("close-" + route, HttpDefaultsProbe.request("GET /" + route + " HTTP/1.1",
                    "Host: localhost", "Connection: close")));
            cases.add(std("head-" + route, HttpDefaultsProbe.request("HEAD /" + route + " HTTP/1.1",
                    "Host: localhost", "Connection: close")));
        }
        cases.add(std("redirect-307", HttpDefaultsProbe.request("GET //healthz HTTP/1.1",
                "Host: localhost", "Connection: close")));
        cases.add(pipe("unread-404-small", body("POST /no-such-http-defaults HTTP/1.1", 8)));
        cases.add(overlap("unread-404-large", body("POST /no-such-http-defaults HTTP/1.1", HttpDefaultsProbe.UNREAD_LIMIT)));
        cases.add(overlap("unread-405-large", body("POST /healthz HTTP/1.1", HttpDefaultsProbe.UNREAD_LIMIT)));
        cases.add(overlap("unread-307-large", body("GET //healthz HTTP/1.1", HttpDefaultsProbe.UNREAD_LIMIT)));
        cases.add(std("expect-404", expect("POST /no-such-http-defaults HTTP/1.1")));
        cases.add(std("expect-405", expect("POST /healthz HTTP/1.1")));
        cases.add(std("expect-307", expect("GET //healthz HTTP/1.1")));
        byte[] keep = HttpDefaultsProbe.request("GET /healthz HTTP/1.1", "Host: localhost");
        cases.add(new HttpDefaultsProbe.Case("keepalive-1", keep, HttpDefaultsProbe.Mode.PIPELINE));
        cases.add(new HttpDefaultsProbe.Case("keepalive-101", keep, HttpDefaultsProbe.Mode.KEEP101));
        cases.add(overlap("head-8193", HttpDefaultsProbe.sizedHead(8193)));
        cases.add(overlap("head-65536", HttpDefaultsProbe.sizedHead(65536)));
        cases.add(overlap("head-65537", HttpDefaultsProbe.sizedHead(65537)));
        cases.add(overlap("head-1048576", HttpDefaultsProbe.sizedHead(1 << 20)));
        cases.add(std("headers-101", HttpDefaultsProbe.headers101()));
        // Complete 1-digit chunk-size lines: 4000 and 4093 bytes are drained by both and the connection stays. 4094
        // bytes is Go's longest line, but its extension (4093 bytes from the ';') is over control-api's limit of 4092
        // (D-10): Java answers 400 and closes. 4096 bytes without a line end, then a half-close, cannot be drained by
        // either.
        cases.add(pipe("chunk-ext-4000", HttpDefaultsProbe.chunkExtension("POST /no-such-http-defaults HTTP/1.1", 4000)));
        cases.add(pipe("chunk-ext-4093", HttpDefaultsProbe.chunkExtension("POST /no-such-http-defaults HTTP/1.1", 4093)));
        cases.add(pipe("chunk-ext-4094", HttpDefaultsProbe.chunkExtension("POST /no-such-http-defaults HTTP/1.1", 4094)));
        cases.add(new HttpDefaultsProbe.Case("chunk-ext-4096", HttpDefaultsProbe.openChunkLine(
                "POST /no-such-http-defaults HTTP/1.1", 4096), HttpDefaultsProbe.Mode.HALF_CLOSE));
        for (String[] pair : targets()) {
            cases.add(std(pair[0], HttpDefaultsProbe.request("GET " + pair[1] + " HTTP/1.1",
                    "Host: localhost", "Connection: close")));
        }
        cases.add(new HttpDefaultsProbe.Case("stall-2s", HttpDefaultsProbe.request("GET /healthz HTTP/1.1",
                "Host: localhost", "Connection: close"), HttpDefaultsProbe.Mode.STALL));
        cases.add(new HttpDefaultsProbe.Case("concurrent-32", HttpDefaultsProbe.request("GET /healthz HTTP/1.1",
                "Host: localhost", "Connection: close"), HttpDefaultsProbe.Mode.BURST));
        cases.add(std("get-error", HttpDefaultsProbe.request("GET /error HTTP/1.1",
                "Host: localhost", "Connection: close")));
        cases.add(std("post-multipart", multipart()));
        return List.copyOf(cases);
    }

    private static byte[] multipart() {
        String body = "--bound\r\nContent-Disposition: form-data; name=\"a\"\r\n\r\nb\r\n--bound--\r\n";
        byte[] head = HttpDefaultsProbe.request("POST /healthz HTTP/1.1", "Host: localhost",
                "Content-Type: multipart/form-data; boundary=bound", "Content-Length: " + body.length(),
                "Connection: close");
        return HttpDefaultsProbe.withBody(head, HttpDefaultsProbe.ascii(body));
    }

    /** The four body bytes travel with the head. Go still sends no 100, because the handler never reads them. */
    private static byte[] expect(String start) {
        byte[] head = HttpDefaultsProbe.request(start, "Host: localhost", "Expect: 100-continue", "Content-Length: 4");
        return HttpDefaultsProbe.withBody(head, HttpDefaultsProbe.ascii("ping"));
    }

    private static byte[] body(String start, int size) {
        byte[] head = HttpDefaultsProbe.request(start, "Host: localhost", "Content-Length: " + size);
        return HttpDefaultsProbe.withBody(head, HttpDefaultsProbe.filled(size, (byte) 'a'));
    }

    private static String[][] targets() {
        String[] chars = {"\"", "<", ">", "[", "]", "^", "`", "{", "|", "}"};
        String[] names = {"quote", "lt", "gt", "lb", "rb", "caret", "tick", "lbrace", "pipe", "rbrace"};
        List<String[]> rows = new ArrayList<>();
        for (int i = 0; i < chars.length; i++) {
            rows.add(new String[] {"target-path-" + names[i], "/x" + chars[i] + "z"});
            rows.add(new String[] {"target-query-" + names[i], "/healthz?q=" + chars[i]});
        }
        rows.add(new String[] {"target-path-percent2f", "/no%2Fsuch"});
        rows.add(new String[] {"target-path-percent5c", "/no%5Csuch"});
        rows.add(new String[] {"target-path-backslash", "/no\\such"});
        rows.add(new String[] {"target-query-percent2f", "/healthz?q=%2F"});
        rows.add(new String[] {"target-query-percent5c", "/healthz?q=%5C"});
        rows.add(new String[] {"target-query-backslash", "/healthz?q=\\"});
        return rows.toArray(String[][]::new);
    }

    private static HttpDefaultsProbe.Case std(String name, byte[] request) {
        return new HttpDefaultsProbe.Case(name, request, HttpDefaultsProbe.Mode.STANDARD);
    }

    private static HttpDefaultsProbe.Case overlap(String name, byte[] request) {
        return new HttpDefaultsProbe.Case(name, request, HttpDefaultsProbe.Mode.OVERLAP);
    }

    private static HttpDefaultsProbe.Case pipe(String name, byte[] request) {
        return new HttpDefaultsProbe.Case(name, request, HttpDefaultsProbe.Mode.PIPELINE);
    }

    private static final class Child {
        final Process process;
        final Path out;
        final Path err;

        Child(Process process, Path out, Path err) {
            this.process = process;
            this.out = out;
            this.err = err;
        }

        byte[] stdout() throws IOException {
            return Files.readAllBytes(out);
        }

        byte[] stderr() throws IOException {
            return Files.readAllBytes(err);
        }

        int exit() {
            try {
                return process.exitValue();
            } catch (IllegalThreadStateException e) {
                return -1;
            }
        }

        void stop() throws IOException, InterruptedException {
            if (process.isAlive()) {
                signal("TERM");
                if (!process.waitFor(8, TimeUnit.SECONDS)) {
                    signal("KILL");
                    process.destroyForcibly();
                    process.waitFor(5, TimeUnit.SECONDS);
                }
            } else {
                process.waitFor(1, TimeUnit.SECONDS);
            }
        }

        private void signal(String name) throws IOException, InterruptedException {
            Process killer = new ProcessBuilder("kill", "-s", name, "--", "-" + process.pid()).start();
            killer.waitFor(2, TimeUnit.SECONDS);
        }
    }
}
