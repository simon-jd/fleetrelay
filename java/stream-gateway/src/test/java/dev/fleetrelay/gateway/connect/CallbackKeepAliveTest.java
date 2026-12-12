package dev.fleetrelay.gateway.connect;

import static java.nio.charset.StandardCharsets.ISO_8859_1;
import static java.nio.charset.StandardCharsets.UTF_8;
import static org.junit.jupiter.api.Assertions.*;

import com.sun.net.httpserver.HttpServer;
import dev.fleetrelay.runtime.Ctx;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.junit.jupiter.api.parallel.Resources;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;

@Timeout(25)
@ResourceLock(Resources.SYSTEM_PROPERTIES)
class CallbackKeepAliveTest {
    private static final String FLAG = "fleetrelay.gateway.callback-keepalive";
    private static final ControlClient.AckBody ACK = new ControlClient.AckBody("ok", "d", 3, "g", 7, "OK", 9);

    // Production reads the property when the gateway creates its singleton bean.
    private static ControlClient client(int port, boolean on) {
        String previous = System.getProperty(FLAG);
        try {
            if (on) System.setProperty(FLAG, "true");
            else System.clearProperty(FLAG);
            return new ControlClient("http://127.0.0.1:" + port, "internal", "operator");
        } finally {
            if (previous == null) System.clearProperty(FLAG);
            else System.setProperty(FLAG, previous);
        }
    }

    private record Request(String method, String protocol, String path, Map<String, List<String>> headers, String body) {}

    @Test
    void bothCallbacksMatchOnTheWireAndShareOneConnection() throws Exception {
        var wire = new CopyOnWriteArrayList<Request>();
        var ports = new CopyOnWriteArrayList<Integer>();
        var connections = new CopyOnWriteArrayList<String>();
        HttpServer stub = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        stub.createContext("/", exchange -> {
            try (exchange) {
                var headers = new TreeMap<String, List<String>>(String.CASE_INSENSITIVE_ORDER);
                headers.putAll(exchange.getRequestHeaders());
                var connection = headers.remove("Connection");
                connections.add(connection == null ? "" : String.join(",", connection));
                wire.add(new Request(exchange.getRequestMethod(), exchange.getProtocol(),
                        exchange.getRequestURI().toString(), headers, new String(exchange.getRequestBody().readAllBytes(), ISO_8859_1)));
                ports.add(exchange.getRemoteAddress().getPort());
                byte[] state = "{\"command\":{},\"duplicate\":false}\n".getBytes(ISO_8859_1);
                exchange.sendResponseHeaders(200, state.length);
                exchange.getResponseBody().write(state);
            }
        });
        stub.start();
        try {
            for (boolean on : List.of(false, true)) {
                try (var client = client(stub.getAddress().getPort(), on)) {
                    client.markDispatched(Ctx.background(), "a", "d", "g", 9);
                    client.ack(Ctx.background(), "a", ACK);
                    client.markDispatched(Ctx.background(), "b", "d", "g", 9);
                }
            }
            assertEquals(6, wire.size());
            assertEquals(wire.subList(0, 3), wire.subList(3, 6));
            assertEquals("HTTP/1.1", wire.get(3).protocol());
            assertEquals(List.of("/v1/commands/a/dispatched", "/v1/commands/a/ack", "/v1/commands/b/dispatched"),
                    wire.subList(0, 3).stream().map(Request::path).toList());
            assertTrue(connections.subList(0, 3).stream().allMatch("close"::equalsIgnoreCase));
            assertTrue(connections.subList(3, 6).stream().noneMatch("close"::equalsIgnoreCase));
            assertEquals(3, ports.subList(0, 3).stream().distinct().count());
            assertEquals(1, ports.subList(3, 6).stream().distinct().count());
        } finally {
            stub.stop(0);
        }
    }

    @Test
    void cancelClosesSocketAfterRequestWasReceived() throws Exception {
        stalled(true, false);
    }

    @Test
    void threeSecondsCoverAStalledStatusLine() throws Exception {
        stalled(false, false);
    }

    @Test
    void threeSecondsAlsoCoverAnIncompleteErrorBody() throws Exception {
        stalled(false, true);
    }

    private static void stalled(boolean cancel, boolean body) throws Exception {
        try (ServerSocket server = listener(0); var client = client(server.getLocalPort(), true)) {
            Ctx ctx = Ctx.background().withCancel();
            long start = System.nanoTime();
            var call = submit(client, ctx, "held");
            try (Socket socket = server.accept()) {
                readPost(socket);
                if (body) write(socket, "HTTP/1.1 409 Conflict\r\nContent-Length: 99\r\n\r\nx");
                if (cancel) ctx.cancel();
                ExecutionException failure = assertThrows(ExecutionException.class,
                        () -> call.get(cancel ? 1 : 5, TimeUnit.SECONDS));
                long elapsed = Duration.ofNanos(System.nanoTime() - start).toMillis();
                if (!cancel) assertTrue(elapsed >= 2600 && elapsed < 4000, "elapsed ms " + elapsed);
                assertTrue(failure.getCause().getMessage().endsWith(cancel ? "context canceled" : "context deadline exceeded"),
                        failure.toString());
                socket.setSoTimeout(1200);
                assertEquals(-1, socket.getInputStream().read());
            } finally {
                ctx.cancel();
            }
        }
    }

    @Test
    void aFullyReceivedPostIsNeverReplayedAndTheNextCallSurvivesRestart() throws Exception {
        var observed = new ArrayList<String>();
        try (ServerSocket first = listener(0); var client = client(first.getLocalPort(), true)) {
            int port = first.getLocalPort();
            var warm = submit(client, Ctx.background(), "warm");
            try (Socket socket = first.accept()) {
                observed.add(readPost(socket));
                write(socket, "HTTP/1.1 204 No Content\r\n\r\n");
                warm.get(2, TimeUnit.SECONDS);
                var lost = submit(client, Ctx.background(), "lost");
                observed.add(readPost(socket));
                socket.close(); // application consumed the POST, response was lost; listener still accepts retries
                assertThrows(ExecutionException.class, () -> lost.get(4, TimeUnit.SECONDS));
                first.setSoTimeout(350);
                assertThrows(java.net.SocketTimeoutException.class, () -> {
                    try (Socket extra = first.accept()) { observed.add(readPost(extra)); }
                });
            }
            first.close();
            try (ServerSocket restarted = listener(port)) {
                var next = submit(client, Ctx.background(), "next");
                try (Socket socket = restarted.accept()) {
                    observed.add(readPost(socket));
                    write(socket, "HTTP/1.1 204 No Content\r\n\r\n");
                    next.get(2, TimeUnit.SECONDS);
                }
            }
            assertEquals(List.of("warm", "lost", "next").stream()
                    .map(id -> "POST /v1/commands/" + id + "/ack HTTP/1.1").toList(), observed);
        }
    }

    static Stream<Arguments> errorReasons() {
        return Stream.of(Callback.values()).flatMap(callback -> Stream.of("", "Conflict", "upstream detail")
                .map(reason -> Arguments.of(callback, reason)));
    }

    @ParameterizedTest
    @MethodSource("errorReasons")
    void callbackErrorPreservesUpstreamStatusLineInBothModes(Callback callback, String reason) throws Exception {
        compareFailure(callback, "409 " + reason, "", " bad ".getBytes(UTF_8),
                "control-api 409 " + reason + ": bad");
    }

    @Test
    void redirectPropagatesTheUpstreamReasonAndDoesNotContactLocation() throws Exception {
        try (ServerSocket target = listener(0)) {
            String location = "Location: http://127.0.0.1:" + target.getLocalPort() + "/redirected\r\n";
            for (Callback callback : Callback.values()) {
                compareFailure(callback, "307 callback moved", location, "redirect body".getBytes(UTF_8),
                        "control-api 307 callback moved: ");
            }
            target.setSoTimeout(250);
            assertThrows(java.net.SocketTimeoutException.class, () -> {
                try (Socket unexpected = target.accept()) {
                    fail("redirect target received a connection");
                }
            });
        }
    }

    @Test
    void errorsLimitTheRawBytesBeforeDecodingAndTrimming() throws Exception {
        String retained = " " + "x".repeat(4091) + " z \t";
        assertEquals(4096, retained.getBytes(UTF_8).length);
        String split = " " + "y".repeat(4094);
        for (Callback callback : Callback.values()) {
            compareFailure(callback, "422 custom", "", (retained + "EXCESS").getBytes(UTF_8),
                    "control-api 422 custom: " + "x".repeat(4091) + " z");
            // The first byte of the euro sign falls at index 4095.
            compareFailure(callback, "422 split", "", (split + "€EXCESS").getBytes(UTF_8),
                    "control-api 422 split: " + "y".repeat(4094) + "\uFFFD");
        }
    }

    private enum Callback {
        DISPATCHED("dispatched"), ACKNOWLEDGED("ack");

        final String path;

        Callback(String path) {
            this.path = path;
        }

        String requestLine(String id) {
            return "POST /v1/commands/" + id + "/" + path + " HTTP/1.1";
        }

        CompletableFuture<Void> start(ControlClient client, String id) {
            return CompletableFuture.runAsync(() -> {
                if (this == DISPATCHED) client.markDispatched(Ctx.background(), id, "d", "g", 9);
                else client.ack(Ctx.background(), id, ACK);
            }, task -> Thread.ofVirtual().start(task));
        }
    }

    private static void compareFailure(Callback callback, String status, String headers, byte[] body,
            String expected) throws Exception {
        String head = "HTTP/1.1 " + status + "\r\n" + headers + "Content-Length: " + body.length + "\r\n\r\n";
        for (boolean on : List.of(false, true)) {
            try (ServerSocket server = listener(0); var client = client(server.getLocalPort(), on)) {
                var call = callback.start(client, "error");
                try (Socket socket = server.accept()) {
                    assertEquals(callback.requestLine("error"), readPost(socket));
                    socket.getOutputStream().write(head.getBytes(ISO_8859_1));
                    socket.getOutputStream().write(body);
                    socket.getOutputStream().flush();
                    var failure = assertThrows(ExecutionException.class, () -> call.get(2, TimeUnit.SECONDS));
                    assertInstanceOf(ControlClient.ControlCallException.class, failure.getCause());
                    assertEquals(expected, failure.getCause().getMessage(), callback + " pooled=" + on);
                }
            }
        }
    }

    @Test
    void finalSuccessHeadersSurviveAnEarlyEofOrAStalledBody() throws Exception {
        for (Callback callback : Callback.values()) {
            for (boolean on : List.of(false, true)) {
                for (boolean eof : List.of(false, true)) {
                    partialSuccess(callback, on, eof);
                }
            }
        }
    }

    private static void partialSuccess(Callback callback, boolean on, boolean eof) throws Exception {
        try (ServerSocket server = listener(0); var client = client(server.getLocalPort(), on)) {
            var first = callback.start(client, "partial");
            try (Socket partial = server.accept()) {
                assertEquals(callback.requestLine("partial"), readPost(partial));
                write(partial, "HTTP/1.1 200 OK\r\nContent-Length: 32\r\n\r\nx");
                if (eof) partial.shutdownOutput();
                first.get(3, TimeUnit.SECONDS);
                if (on) { // without the pool the socket was still open after 3.5 s, as before this option
                    partial.setSoTimeout(3500);
                    assertEquals(-1, partial.getInputStream().read(), "incomplete connection was not discarded");
                }

                var next = callback.start(client, "next");
                try (Socket fresh = server.accept()) {
                    assertNotEquals(partial.getRemoteSocketAddress(), fresh.getRemoteSocketAddress());
                    assertEquals(callback.requestLine("next"), readPost(fresh));
                    write(fresh, "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok");
                    next.get(2, TimeUnit.SECONDS);
                }
                server.setSoTimeout(150);
                assertThrows(java.net.SocketTimeoutException.class, () -> {
                    try (Socket unexpected = server.accept()) {
                        fail("unexpected additional connection after two POSTs");
                    }
                });
            }
        }
    }

    private static CompletableFuture<Void> submit(ControlClient client, Ctx ctx, String id) {
        return CompletableFuture.runAsync(() -> client.ack(ctx, id, ACK), task -> Thread.ofVirtual().start(task));
    }

    private static ServerSocket listener(int port) throws IOException {
        var server = new ServerSocket();
        server.setReuseAddress(true);
        server.bind(new InetSocketAddress("127.0.0.1", port));
        server.setSoTimeout(4500);
        return server;
    }

    private static String readPost(Socket socket) throws IOException {
        socket.setSoTimeout(4500);
        var input = socket.getInputStream();
        var header = new StringBuilder();
        while (header.length() < 8192 && header.indexOf("\r\n\r\n") < 0) {
            int next = input.read();
            assertTrue(next >= 0, "incomplete headers");
            header.append((char) next);
        }
        String[] lines = header.toString().split("\r\n");
        int length = -1;
        for (var line : lines) {
            if (line.regionMatches(true, 0, "Content-Length: ", 0, 16)) length = Integer.parseInt(line.substring(16));
        }
        assertTrue(length > 0);
        assertEquals(length, input.readNBytes(length).length);
        return lines[0];
    }

    private static void write(Socket socket, String response) throws IOException {
        socket.getOutputStream().write(response.getBytes(ISO_8859_1));
        socket.getOutputStream().flush();
    }
}
