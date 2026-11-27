package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.runtime.RouteBodies.Service;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;
import org.junit.jupiter.api.Test;

class GoHttpGoldenTest {

    private static final Pattern HANDLE = Pattern.compile("Handle(?:Func)?\\(\"([^\"]+)\"");

    @Test
    void controlApiMatchesGo() throws Exception {
        compare(Service.CONTROL, "control-api.tsv", List.of("internal/controlhttp/server.go"));
    }

    @Test
    void gatewayMatchesGo() throws Exception {
        compare(Service.GATEWAY, "gateway.tsv", List.of("cmd/stream-gateway/main.go"));
    }

    @Test
    void dispatcherMatchesGo() throws Exception {
        compare(Service.DISPATCHER, "dispatcher.tsv", List.of("cmd/dispatcher/main.go", "cmd/dispatcher/outbox.go"));
        String outbox = Files.readString(repo().resolve("cmd/dispatcher/outbox.go"));
        assertTrue(outbox.contains("fleetrelay_outbox_pending %d"));
        assertTrue(outbox.contains("%.6f"));
    }

    @Test
    void sniffMatchesGo() throws Exception {
        for (String line : Files.readAllLines(fixture("sniff.tsv"))) {
            if (line.isEmpty()) {
                continue;
            }
            String[] column = line.split("\t", -1);
            byte[] body = Base64.getDecoder().decode(column[2]);
            assertEquals(column[1], GoHttp.detectContentType(body), column[0]);
        }
    }

    private static void compare(Service service, String golden, List<String> sources) throws Exception {
        List<Row> rows = rows(golden);
        Set<String> fromGo = patterns(sources);
        Set<String> fromGolden = new LinkedHashSet<>();
        Set<String> targets = new LinkedHashSet<>();
        for (Row row : rows) {
            targets.add(row.method + "\t" + row.target);
            if (!row.kind.equals("redirect") && !row.kind.equals("not-found") && !row.kind.equals("method-not-allowed")) {
                fromGolden.add(row.kind);
            }
        }
        assertEquals(fromGo, fromGolden, golden);
        for (String method : List.of("GET", "HEAD", "POST")) {
            assertTrue(targets.contains(method + "\t//healthz?a=1&b=%2F"), method);
            assertTrue(targets.contains(method + "\t/v1/./devices?x=1"), method);
        }
        GoMux mux = mux(fromGo);
        for (Row row : rows) {
            Played played = play(service, mux, row.method, row.target);
            boolean websocket = ("GET".equals(row.method) || "HEAD".equals(row.method)) && "/ws".equals(pathOf(row.target));
            if (websocket) {
                assertEquals("GET /ws", played.pattern, row.target);
                assertTrue(
                        !played.kind.equals("redirect")
                                && !played.kind.equals("not-found")
                                && !played.kind.equals("method-not-allowed"),
                        row.method + " " + row.target);
            } else {
                assertEquals(row.status, played.status, row.method + " " + row.target);
                assertArrayEquals(row.body, played.body, row.method + " " + row.target);
            }
            assertEquals(row.contentType, played.contentType, row.method + " " + row.target);
            assertEquals(row.allow, played.allow, row.method + " " + row.target);
            assertEquals(row.location, played.location, row.method + " " + row.target);
            assertEquals(row.nosniff, played.nosniff, row.method + " " + row.target);
            assertEquals(row.kind, played.kind, row.method + " " + row.target);
        }
    }

    static GoMux mux(Set<String> patterns) {
        GoMux.Builder builder = GoMux.builder();
        for (String pattern : patterns) {
            builder.handle(pattern);
        }
        return builder.build();
    }

    static List<Row> rows(String name) throws IOException {
        List<Row> rows = new ArrayList<>();
        for (String line : Files.readAllLines(fixture(name))) {
            if (!line.isEmpty()) {
                rows.add(Row.parse(line));
            }
        }
        return rows;
    }

    static Played play(Service service, GoMux mux, String method, String target) throws IOException {
        String path = pathOf(target);
        String query = queryOf(target);
        GoMux.Decision decision = mux.decide(method, path, query);
        RecordingResponse response = new RecordingResponse();
        boolean head = "HEAD".equals(method);
        HttpServletResponse wrapped = head
                ? GoHttp.sniffing(GoHttp.discardingBody(response))
                : GoHttp.sniffing(response);
        if (decision.kind == GoMux.Kind.MATCH) {
            RouteBodies.write(service, decision.pattern, wrapped);
        } else {
            GoHttp.writeDecision(wrapped, method, decision);
        }
        String kind = switch (decision.kind) {
            case REDIRECT -> "redirect";
            case NOT_FOUND -> "not-found";
            case METHOD_NOT_ALLOWED -> "method-not-allowed";
            case MATCH -> decision.pattern;
        };
        return new Played(
                response.getStatus(),
                response.header("Content-Type"),
                response.header("Allow"),
                response.header("Location"),
                "nosniff".equals(response.header("X-Content-Type-Options")) ? "1" : "0",
                response.body(),
                kind,
                decision.pattern);
    }

    static String pathOf(String target) {
        int query = target.indexOf('?');
        return query < 0 ? target : target.substring(0, query);
    }

    static String queryOf(String target) {
        int query = target.indexOf('?');
        return query < 0 ? null : target.substring(query + 1);
    }

    static Set<String> patterns(List<String> sources) throws IOException {
        Set<String> found = new LinkedHashSet<>();
        for (String source : sources) {
            String text = Files.readString(repo().resolve(source));
            java.util.regex.Matcher matcher = HANDLE.matcher(text);
            while (matcher.find()) {
                found.add(matcher.group(1));
            }
        }
        return found;
    }

    static Path repo() {
        Path dir = Path.of(System.getProperty("user.dir")).toAbsolutePath();
        while (dir != null) {
            if (Files.isRegularFile(dir.resolve("go.mod"))) {
                return dir;
            }
            dir = dir.getParent();
        }
        throw new IllegalStateException("go.mod not found from " + System.getProperty("user.dir"));
    }

    private static Path fixture(String name) {
        return repo().resolve("java/fleetrelay-runtime/src/test/resources/go-fixtures").resolve(name);
    }

    record Row(
            String method,
            String target,
            int status,
            String contentType,
            String allow,
            String location,
            String nosniff,
            byte[] body,
            String kind) {
        static Row parse(String line) {
            String[] column = line.split("\t", -1);
            return new Row(
                    column[0],
                    column[1],
                    Integer.parseInt(column[2]),
                    column[3],
                    column[4],
                    column[5],
                    column[6],
                    Base64.getDecoder().decode(column[7]),
                    column[8]);
        }
    }

    record Played(
            int status,
            String contentType,
            String allow,
            String location,
            String nosniff,
            byte[] body,
            String kind,
            String pattern) {}
}
