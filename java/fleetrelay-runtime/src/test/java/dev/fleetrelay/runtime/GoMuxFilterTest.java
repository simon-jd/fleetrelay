package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.runtime.GoHttpGoldenTest.Played;
import dev.fleetrelay.runtime.GoHttpGoldenTest.Row;
import dev.fleetrelay.runtime.RouteBodies.Service;
import jakarta.servlet.DispatcherType;
import jakarta.servlet.ServletOutputStream;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.HexFormat;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.springframework.boot.tomcat.servlet.TomcatServletWebServerFactory;
import org.springframework.boot.web.server.WebServer;
import org.springframework.http.HttpInputMessage;
import org.springframework.http.HttpOutputMessage;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ProblemDetail;
import org.springframework.http.converter.AbstractHttpMessageConverter;
import org.springframework.http.converter.HttpMessageConverters;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.web.bind.annotation.ControllerAdvice;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.context.support.AnnotationConfigWebApplicationContext;
import org.springframework.web.servlet.DispatcherServlet;
import org.springframework.web.servlet.config.annotation.EnableWebMvc;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;

/** H2. Raw sockets, Boot's Tomcat factory, and measured connector deviations. */
class GoMuxFilterTest {

    private static Path deviations() {
        return GoHttpGoldenTest.repo().resolve("java/fleetrelay-runtime/target/diagnostics/tomcat-deviations.txt");
    }

    @BeforeAll
    static void clearDeviations() throws IOException {
        Path out = deviations();
        Files.createDirectories(out.getParent());
        Files.writeString(out, "");
    }

    @Test
    void controlApiThroughTomcat() throws Exception {
        serve(Service.CONTROL, "control-api.tsv", List.of("internal/controlhttp/server.go"));
    }

    @Test
    void gatewayThroughTomcat() throws Exception {
        serve(Service.GATEWAY, "gateway.tsv", List.of("cmd/stream-gateway/main.go"));
    }

    @Test
    void dispatcherThroughTomcat() throws Exception {
        serve(Service.DISPATCHER, "dispatcher.tsv", List.of("cmd/dispatcher/main.go", "cmd/dispatcher/outbox.go"));
    }

    @Test
    void matchedBoomIsProblemDetailAndMissesAreNot() throws Exception {
        ServiceHolder holder = new ServiceHolder(Service.CONTROL, GoHttpGoldenTest.mux(GoHttpGoldenTest.patterns(
                List.of("internal/controlhttp/server.go"))));
        RecordingMuxFilter filter = new RecordingMuxFilter(new GoMuxFilter(holder.mux));
        WebServer server = start(holder, filter);
        try {
            long before = filter.entries();
            RawResponse boom = exchange(server.getPort(), "GET", "/healthz", "X-Boom: 1\r\n");
            assertTrue(filter.entries() > before);
            assertEquals(500, boom.status);
            assertTrue(boom.header("Content-Type").contains("application/problem+json"), boom.header("Content-Type"));
            String body = new String(boom.body, StandardCharsets.UTF_8);
            assertTrue(body.contains("\"status\":500"), body);
            assertFalse(body.contains("404 page not found"), body);
            RawResponse missing = exchange(server.getPort(), "GET", "/no-such-route", "");
            assertEquals("404 page not found\n", new String(missing.body, StandardCharsets.UTF_8));
            assertFalse(missing.header("Content-Type").contains("problem+json"));
            RawResponse wrong = exchange(server.getPort(), "POST", "/healthz", "");
            assertEquals(405, wrong.status);
            assertFalse(new String(wrong.body, StandardCharsets.UTF_8).contains("problem+json"));
        } finally {
            server.stop();
        }
    }

    @Test
    void writerFlushAndCharsetStayOnTheGoHeader() throws Exception {
        ServiceHolder holder = new ServiceHolder(Service.CONTROL, GoHttpGoldenTest.mux(GoHttpGoldenTest.patterns(
                List.of("internal/controlhttp/server.go"))));
        RecordingMuxFilter filter = new RecordingMuxFilter(new GoMuxFilter(holder.mux));
        WebServer server = start(holder, filter);
        try {
            RawResponse utf8 = exchange(server.getPort(), "GET", "/healthz", "X-Probe: writer-utf8\r\n");
            assertEquals(200, utf8.status);
            assertEquals("text/plain; charset=utf-8", utf8.header("Content-Type"));
            assertEquals(1, charsetCount(utf8.header("Content-Type")));
            assertFalse(utf8.header("Content-Type").toLowerCase(Locale.ROOT).contains("iso-8859-1"));
            assertArrayEquals(new byte[] {0x63, 0x61, 0x66, (byte) 0xc3, (byte) 0xa9, 0x0a}, utf8.body);

            RawResponse metrics = exchange(server.getPort(), "GET", "/healthz", "X-Probe: writer-metrics\r\n");
            assertEquals("text/plain; version=0.0.4; charset=utf-8", metrics.header("Content-Type"));
            assertEquals(1, charsetCount(metrics.header("Content-Type")));

            RawResponse charset = exchange(server.getPort(), "GET", "/healthz", "X-Probe: charset-after\r\n");
            assertEquals("text/plain; charset=utf-8", charset.header("Content-Type"));
            assertEquals(1, charsetCount(charset.header("Content-Type")));
            assertArrayEquals(new byte[] {'x'}, charset.body);

            RawResponse locale = exchange(server.getPort(), "GET", "/healthz", "X-Probe: locale-after\r\n");
            assertEquals("text/plain; charset=utf-8", locale.header("Content-Type"));
            assertEquals(1, charsetCount(locale.header("Content-Type")));

            RawResponse sniffed = exchange(server.getPort(), "GET", "/healthz", "X-Probe: writer-sniff\r\n");
            assertEquals("text/plain; charset=utf-8", sniffed.header("Content-Type"));
            assertArrayEquals("{\"status\":\"ok\"}".getBytes(StandardCharsets.UTF_8), sniffed.body);

            holder.committedAfterFlush = false;
            RawResponse flushed = exchange(server.getPort(), "GET", "/healthz", "X-Probe: flush\r\n");
            assertTrue(holder.committedAfterFlush);
            assertArrayEquals(new byte[] {'a'}, flushed.body);

            RawResponse head = exchange(server.getPort(), "HEAD", "/healthz", "X-Probe: head-writer\r\n");
            assertEquals(200, head.status);
            assertEquals(0, head.body.length);
            assertEquals("text/plain; charset=utf-8", head.header("Content-Type"));
        } finally {
            server.stop();
        }
    }

    @Test
    void commandIdsAreUuidTextAndDeviceIdIsNotAPathSegment() throws Exception {
        Path root = GoHttpGoldenTest.repo();
        String memory = Files.readString(root.resolve("internal/control/memory/store.go"));
        String postgres = Files.readString(root.resolve("internal/control/postgres/store.go"));
        assertTrue(memory.contains("uuid.NewString()"));
        assertTrue(postgres.contains("uuid.NewString()"));
        String migration = Files.readString(root.resolve("migrations/000001_initial.up.sql"));
        assertTrue(migration.contains("device_id text"));
        Set<String> patterns = GoHttpGoldenTest.patterns(List.of("internal/controlhttp/server.go"));
        assertTrue(patterns.contains("GET /v1/commands/{id}"));
        assertTrue(patterns.contains("POST /v1/commands/{id}/dispatched"));
        assertTrue(patterns.contains("POST /v1/commands/{id}/ack"));
        assertTrue(patterns.contains("GET /v1/devices"));
        for (String pattern : patterns) {
            assertFalse(pattern.contains("{device"), pattern);
            if (pattern.contains("{")) {
                assertTrue(
                        pattern.equals("GET /v1/commands/{id}")
                                || pattern.equals("POST /v1/commands/{id}/dispatched")
                                || pattern.equals("POST /v1/commands/{id}/ack"),
                        pattern);
            }
        }
    }

    /** A response-wrapping filter ahead of GoMuxFilter must not bring back Tomcat's {@code ;charset=} form. */
    @Test
    void outerResponseWrapperKeepsTheGoHeader() throws Exception {
        ServiceHolder holder = new ServiceHolder(Service.CONTROL, GoHttpGoldenTest.mux(GoHttpGoldenTest.patterns(
                List.of("internal/controlhttp/server.go"))));
        RecordingMuxFilter filter = new RecordingMuxFilter(new GoMuxFilter(holder.mux));
        WebServer server = start(holder, filter, true);
        try {
            RawResponse missing = exchange(server.getPort(), "GET", "/nope", "");
            RawResponse wrong = exchange(server.getPort(), "DELETE", "/healthz", "");
            RawResponse utf8 = exchange(server.getPort(), "GET", "/healthz", "X-Probe: writer-utf8\r\n");
            assertEquals(404, missing.status);
            assertEquals("text/plain; charset=utf-8", missing.header("Content-Type"));
            assertEquals(405, wrong.status);
            assertEquals("text/plain; charset=utf-8", wrong.header("Content-Type"));
            assertEquals("text/plain; charset=utf-8", utf8.header("Content-Type"));
        } finally {
            server.stop();
        }
    }

    private static void serve(Service service, String golden, List<String> sources) throws Exception {
        ServiceHolder holder = new ServiceHolder(service, GoHttpGoldenTest.mux(GoHttpGoldenTest.patterns(sources)));
        RecordingMuxFilter filter = new RecordingMuxFilter(new GoMuxFilter(holder.mux));
        WebServer server = start(holder, filter);
        try {
            Set<String> expected = expectedDeviations(service);
            Set<String> observedDeviations = new TreeSet<>();
            for (Row row : GoHttpGoldenTest.rows(golden)) {
                long before = filter.entries();
                RawResponse response = exchange(server.getPort(), row.method(), row.target(), "");
                boolean entered = filter.entries() > before;
                String observed = entered ? filter.observedTarget() : null;
                if (!entered || (observed != null && !observed.equals(row.target()))) {
                    recordDeviation(row, response, entered, observed);
                    assertFalse(treeContains(row.target()), row.target());
                    String key = deviationKey(
                            row.method(),
                            row.target(),
                            entered,
                            observed,
                            response.status,
                            response.header("Content-Type"),
                            response.header("Allow"),
                            response.header("Location"),
                            response.header("X-Content-Type-Options").equals("nosniff") ? "1" : "0",
                            response.body);
                    assertTrue(expected.contains(key), service + " " + key);
                    observedDeviations.add(key);
                    continue;
                }
                Played played = GoHttpGoldenTest.play(service, holder.mux, row.method(), row.target());
                boolean websocket = ("GET".equals(row.method()) || "HEAD".equals(row.method()))
                        && "/ws".equals(GoHttpGoldenTest.pathOf(row.target()));
                if (!websocket) {
                    assertEquals(played.status(), response.status, row.method() + " " + row.target());
                    assertArrayEquals(played.body(), response.body, row.method() + " " + row.target());
                }
                assertEquals(played.contentType(), response.header("Content-Type"), row.method() + " " + row.target());
                assertEquals(played.allow(), response.header("Allow"), row.method() + " " + row.target());
                assertEquals(played.location(), response.header("Location"), row.method() + " " + row.target());
                assertEquals(played.nosniff(), response.header("X-Content-Type-Options").equals("nosniff") ? "1" : "0");
            }
            assertEquals(expected, observedDeviations, service.name());
        } finally {
            server.stop();
        }
    }

    private static Set<String> expectedDeviations(Service service) {
        String invalid = tomcatBadRequest("Invalid URI");
        String slash = tomcatBadRequest("Invalid URI: [The encoded slash character is not allowed]");
        if (invalid.length() != 792 || slash.length() != 838) {
            throw new IllegalStateException(invalid.length() + " " + slash.length());
        }
        String invalidHash = sha256(invalid.getBytes(StandardCharsets.UTF_8));
        String slashHash = sha256(slash.getBytes(StandardCharsets.UTF_8));
        String emptyHash = sha256(new byte[0]);
        List<String> invalidTargets = new ArrayList<>();
        invalidTargets.add("/../healthz");
        invalidTargets.add("/../metrics");
        invalidTargets.add("/../readyz");
        List<String> slashTargets = new ArrayList<>();
        slashTargets.add("/healthz/%2F");
        if (service == Service.CONTROL) {
            invalidTargets.add("/../v1/commands");
            invalidTargets.add("/../v1/commands/abc");
            invalidTargets.add("/../v1/commands/abc/ack");
            invalidTargets.add("/../v1/commands/abc/dispatched");
            invalidTargets.add("/../v1/devices");
            invalidTargets.add("/../v1/leases/acquire");
            invalidTargets.add("/../v1/sessions");
            invalidTargets.add("/v1/commands/%5C");
            invalidTargets.add("/v1/commands/%5C/ack");
            invalidTargets.add("/v1/commands/%5C/dispatched");
            slashTargets.add("/v1/commands/%2F");
            slashTargets.add("/v1/commands/%2F/ack");
            slashTargets.add("/v1/commands/%2F/dispatched");
        } else if (service == Service.GATEWAY) {
            invalidTargets.add("/../ws");
        }
        Set<String> keys = new TreeSet<>();
        for (String method : List.of("DELETE", "GET", "HEAD", "POST", "PUT")) {
            String invalidBody = "HEAD".equals(method) ? emptyHash : invalidHash;
            String slashBody = "HEAD".equals(method) ? emptyHash : slashHash;
            for (String target : invalidTargets) {
                keys.add(pinned(method, target, invalidBody));
            }
            for (String target : slashTargets) {
                keys.add(pinned(method, target, slashBody));
            }
        }
        int count = switch (service) {
            case CONTROL -> 85;
            case GATEWAY -> 25;
            case DISPATCHER -> 20;
        };
        if (keys.size() != count) {
            throw new IllegalStateException(service + " " + keys.size());
        }
        return keys;
    }

    private static String tomcatBadRequest(String message) {
        return "<!doctype html><html lang=\"en\"><head><title>HTTP Status 400 \u2013 Bad Request</title>"
                + "<style type=\"text/css\">body {font-family:Tahoma,Arial,sans-serif;} h1, h2, h3, b "
                + "{color:white;background-color:#525D76;} h1 {font-size:22px;} h2 {font-size:16px;} "
                + "h3 {font-size:14px;} p {font-size:12px;} a {color:black;} .line {height:1px;"
                + "background-color:#525D76;border:none;}</style></head><body><h1>HTTP Status 400 \u2013 Bad Request</h1>"
                + "<hr class=\"line\" /><p><b>Type</b> Status Report</p><p><b>Message</b> "
                + message
                + "</p><p><b>Description</b> The server cannot or will not process the request due to something "
                + "that is perceived to be a client error (e.g., malformed request syntax, invalid request "
                + "message framing, or deceptive request routing).</p><hr class=\"line\" />"
                + "<h3>Apache Tomcat/11.0.27</h3></body></html>";
    }

    private static String pinned(String method, String target, String hash) {
        return String.join(
                "\t",
                method,
                target,
                "false",
                "null",
                "400",
                "text/html;charset=utf-8",
                "",
                "",
                "0",
                hash);
    }

    private static String deviationKey(
            String method,
            String target,
            boolean entered,
            String observed,
            int status,
            String contentType,
            String allow,
            String location,
            String nosniff,
            byte[] body) {
        return String.join(
                "\t",
                method,
                target,
                Boolean.toString(entered),
                observed == null ? "null" : observed,
                Integer.toString(status),
                contentType,
                allow,
                location,
                nosniff,
                sha256(body));
    }

    private static String sha256(byte[] body) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(body));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static int charsetCount(String header) {
        int count = 0;
        String lower = header.toLowerCase(Locale.ROOT);
        int from = 0;
        while (true) {
            int at = lower.indexOf("charset=", from);
            if (at < 0) {
                return count;
            }
            count++;
            from = at + "charset=".length();
        }
    }

    private static void recordDeviation(Row row, RawResponse response, boolean entered, String observed)
            throws IOException {
        String line = row.method()
                + "\t"
                + row.target()
                + "\tentered="
                + entered
                + "\tobserved="
                + observed
                + "\tstatus="
                + response.status
                + "\tctype="
                + response.header("Content-Type")
                + "\tallow="
                + response.header("Allow")
                + "\tlocation="
                + response.header("Location")
                + "\tnosniff="
                + (response.header("X-Content-Type-Options").equals("nosniff") ? "1" : "0")
                + "\tbody="
                + new String(response.body, StandardCharsets.UTF_8).replace("\n", "\\n");
        System.out.println("tomcat deviation " + line);
        Files.writeString(deviations(), line + "\n", StandardOpenOption.CREATE, StandardOpenOption.APPEND);
    }

    private static boolean treeContains(String rawTarget) throws IOException {
        Path root = GoHttpGoldenTest.repo();
        List<Path> dirs = new ArrayList<>();
        for (String name : List.of("cmd", "internal", "tests", "scripts", "deploy")) {
            dirs.add(root.resolve(name));
        }
        dirs.add(root.resolve("web/src"));
        Path java = root.resolve("java");
        if (Files.isDirectory(java)) {
            try (var children = Files.list(java)) {
                children.filter(Files::isDirectory).map(path -> path.resolve("src/main")).forEach(dirs::add);
            }
        }
        byte[] needle = rawTarget.getBytes(StandardCharsets.UTF_8);
        for (Path dir : dirs) {
            if (!Files.isDirectory(dir)) {
                continue;
            }
            try (var walk = Files.walk(dir)) {
                for (Path file : walk.filter(Files::isRegularFile).toList()) {
                    String text = file.toString().replace('\\', '/');
                    if (text.contains("/src/test/") || text.contains("/target/")) {
                        continue;
                    }
                    byte[] bytes = Files.readAllBytes(file);
                    if (indexOf(bytes, needle) >= 0) {
                        System.out.println("deviation path found in " + file);
                        return true;
                    }
                }
            }
        }
        return false;
    }

    private static int indexOf(byte[] haystack, byte[] needle) {
        if (needle.length == 0 || haystack.length < needle.length) {
            return -1;
        }
        for (int i = 0; i <= haystack.length - needle.length; i++) {
            boolean match = true;
            for (int j = 0; j < needle.length; j++) {
                if (haystack[i + j] != needle[j]) {
                    match = false;
                    break;
                }
            }
            if (match) {
                return i;
            }
        }
        return -1;
    }

    private static WebServer start(ServiceHolder holder, RecordingMuxFilter filter) throws Exception {
        return start(holder, filter, false);
    }

    private static WebServer start(ServiceHolder holder, RecordingMuxFilter filter, boolean outerWrapper)
            throws Exception {
        AnnotationConfigWebApplicationContext context = new AnnotationConfigWebApplicationContext();
        context.register(WebConfig.class);
        DispatcherServlet servlet = new DispatcherServlet(context);
        TomcatServletWebServerFactory factory = new TomcatServletWebServerFactory();
        factory.setPort(0);
        factory.setAddress(InetAddress.getByName("127.0.0.1"));
        factory.setRegisterDefaultServlet(false);
        WebServer server = factory.getWebServer(servletContext -> {
            servletContext.setAttribute("fleetrelay.service", holder);
            if (outerWrapper) {
                jakarta.servlet.Filter outer = (request, response, chain) -> chain.doFilter(
                        request, new jakarta.servlet.http.HttpServletResponseWrapper((HttpServletResponse) response));
                servletContext.addFilter("outer", outer)
                        .addMappingForUrlPatterns(EnumSet.of(DispatcherType.REQUEST), false, "/*");
            }
            var registration = servletContext.addFilter("gomux", filter);
            registration.addMappingForUrlPatterns(EnumSet.of(DispatcherType.REQUEST), false, "/*");
            var dispatcher = servletContext.addServlet("dispatcher", servlet);
            dispatcher.setLoadOnStartup(1);
            dispatcher.addMapping("/");
        });
        server.start();
        return server;
    }

    private static RawResponse exchange(int port, String method, String target, String extra) throws IOException {
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress("127.0.0.1", port), 5_000);
            socket.setSoTimeout(5_000);
            String request = method
                    + " "
                    + target
                    + " HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
                    + extra
                    + "\r\n";
            socket.getOutputStream().write(request.getBytes(StandardCharsets.ISO_8859_1));
            socket.getOutputStream().flush();
            ByteArrayOutputStream raw = new ByteArrayOutputStream();
            InputStream in = socket.getInputStream();
            in.transferTo(raw);
            return RawResponse.parse(raw.toByteArray());
        }
    }

    static final class ServiceHolder {
        final Service service;
        final GoMux mux;
        volatile boolean committedAfterFlush;

        ServiceHolder(Service service, GoMux mux) {
            this.service = service;
            this.mux = mux;
        }
    }

    @org.springframework.context.annotation.Configuration
    @EnableWebMvc
    static class WebConfig implements WebMvcConfigurer {
        @Override
        public void configureMessageConverters(HttpMessageConverters.ServerBuilder builder) {
            builder.addCustomConverter(new ProblemJsonConverter());
        }

        @org.springframework.context.annotation.Bean
        Api api() {
            return new Api();
        }

        @org.springframework.context.annotation.Bean
        Advice advice() {
            return new Advice();
        }
    }

    @RestController
    static class Api {
        @RequestMapping("/**")
        public void handle(HttpServletRequest request, HttpServletResponse response) throws IOException {
            if ("1".equals(request.getHeader("X-Boom"))) {
                throw new Boom();
            }
            String probe = request.getHeader("X-Probe");
            if (probe != null) {
                writeProbe(request, response, probe);
                return;
            }
            ServiceHolder holder = (ServiceHolder) request.getServletContext().getAttribute("fleetrelay.service");
            String uri = request.getRequestURI();
            String context = request.getContextPath();
            if (context != null && !context.isEmpty() && uri.startsWith(context)) {
                uri = uri.substring(context.length());
            }
            GoMux.Decision decision = holder.mux.decide(request.getMethod(), uri, request.getQueryString());
            RouteBodies.write(holder.service, decision.pattern, response);
        }

        private static void writeProbe(HttpServletRequest request, HttpServletResponse response, String probe)
                throws IOException {
            switch (probe) {
                case "writer-utf8" -> {
                    response.setContentType("text/plain; charset=utf-8");
                    response.getWriter().write("caf\u00e9\n");
                }
                case "writer-metrics" -> {
                    response.setContentType("text/plain; version=0.0.4; charset=utf-8");
                    response.getWriter().write("metrics\n");
                }
                case "charset-after" -> {
                    response.setContentType("text/plain; charset=utf-8");
                    response.setCharacterEncoding("UTF-8");
                    response.getOutputStream().write(new byte[] {'x'});
                }
                case "locale-after" -> {
                    response.setContentType("text/plain; charset=utf-8");
                    response.setLocale(Locale.FRANCE);
                    response.getOutputStream().write(new byte[] {'x'});
                }
                case "writer-sniff" -> response.getWriter().write("{\"status\":\"ok\"}");
                case "flush" -> {
                    ServletOutputStream out = response.getOutputStream();
                    out.write('a');
                    out.flush();
                    ServiceHolder holder =
                            (ServiceHolder) request.getServletContext().getAttribute("fleetrelay.service");
                    holder.committedAfterFlush = response.isCommitted();
                }
                case "head-writer" -> response.getWriter().write("{\"status\":\"ok\"}");
                default -> throw new IllegalArgumentException(probe);
            }
        }
    }

    @ControllerAdvice
    static class Advice {
        @ExceptionHandler(Boom.class)
        public ProblemDetail boom() {
            return ProblemDetail.forStatus(HttpStatus.INTERNAL_SERVER_ERROR);
        }
    }

    static final class Boom extends RuntimeException {}

    /** Test converter so a {@link ProblemDetail} advice body is problem+json without a Jackson dependency. */
    static final class ProblemJsonConverter extends AbstractHttpMessageConverter<ProblemDetail> {
        ProblemJsonConverter() {
            super(MediaType.APPLICATION_PROBLEM_JSON);
        }

        @Override
        protected boolean supports(Class<?> clazz) {
            return ProblemDetail.class.isAssignableFrom(clazz);
        }

        @Override
        protected ProblemDetail readInternal(Class<? extends ProblemDetail> clazz, HttpInputMessage input)
                throws HttpMessageNotReadableException {
            throw new HttpMessageNotReadableException("unused", input);
        }

        @Override
        protected void writeInternal(ProblemDetail detail, HttpOutputMessage output) throws IOException {
            byte[] body = ("{\"status\":" + detail.getStatus() + "}").getBytes(StandardCharsets.UTF_8);
            output.getBody().write(body);
        }
    }

    private static final class RawResponse {
        final int status;
        final Map<String, String> headers;
        final byte[] body;

        private RawResponse(int status, Map<String, String> headers, byte[] body) {
            this.status = status;
            this.headers = headers;
            this.body = body;
        }

        String header(String name) {
            String value = headers.get(name.toLowerCase(Locale.ROOT));
            return value == null ? "" : value;
        }

        static RawResponse parse(byte[] raw) {
            int split = indexOf(raw, "\r\n\r\n".getBytes(StandardCharsets.ISO_8859_1));
            if (split < 0) {
                throw new IllegalStateException("no header end");
            }
            String head = new String(raw, 0, split, StandardCharsets.ISO_8859_1);
            String[] lines = head.split("\r\n");
            int status = Integer.parseInt(lines[0].split(" ")[1]);
            Map<String, String> headers = new TreeMap<>();
            for (int i = 1; i < lines.length; i++) {
                int colon = lines[i].indexOf(':');
                if (colon > 0) {
                    headers.put(lines[i].substring(0, colon).trim().toLowerCase(Locale.ROOT), lines[i].substring(colon + 1).trim());
                }
            }
            byte[] rest = new byte[raw.length - split - 4];
            System.arraycopy(raw, split + 4, rest, 0, rest.length);
            String encoding = headers.getOrDefault("transfer-encoding", "");
            byte[] body;
            if (encoding.toLowerCase(Locale.ROOT).contains("chunked")) {
                body = decodeChunks(rest);
            } else if (headers.containsKey("content-length")) {
                int length = Integer.parseInt(headers.get("content-length"));
                body = new byte[Math.min(length, rest.length)];
                System.arraycopy(rest, 0, body, 0, body.length);
            } else {
                body = rest;
            }
            return new RawResponse(status, headers, body);
        }

        private static byte[] decodeChunks(byte[] raw) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            int idx = 0;
            while (idx < raw.length) {
                int line = indexOfFrom(raw, idx, "\r\n".getBytes(StandardCharsets.ISO_8859_1));
                if (line < 0) {
                    break;
                }
                String sizeText = new String(raw, idx, line - idx, StandardCharsets.ISO_8859_1);
                int semi = sizeText.indexOf(';');
                if (semi >= 0) {
                    sizeText = sizeText.substring(0, semi);
                }
                int size = Integer.parseInt(sizeText.trim(), 16);
                idx = line + 2;
                if (size == 0) {
                    break;
                }
                out.write(raw, idx, size);
                idx += size + 2;
            }
            return out.toByteArray();
        }

        private static int indexOf(byte[] haystack, byte[] needle) {
            return indexOfFrom(haystack, 0, needle);
        }

        private static int indexOfFrom(byte[] haystack, int from, byte[] needle) {
            for (int i = from; i <= haystack.length - needle.length; i++) {
                boolean match = true;
                for (int j = 0; j < needle.length; j++) {
                    if (haystack[i + j] != needle[j]) {
                        match = false;
                        break;
                    }
                }
                if (match) {
                    return i;
                }
            }
            return -1;
        }
    }
}
