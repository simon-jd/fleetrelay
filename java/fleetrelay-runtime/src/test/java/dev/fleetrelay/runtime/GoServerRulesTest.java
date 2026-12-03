package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import jakarta.servlet.AsyncContext;
import jakarta.servlet.http.HttpServlet;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import org.apache.catalina.connector.Connector;
import org.apache.coyote.http11.AbstractHttp11Protocol;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.springframework.boot.tomcat.servlet.TomcatServletWebServerFactory;
import org.springframework.boot.web.server.WebServer;

/**
 * {@link GoServerRules} on a real Tomcat connector with {@link GoTomcatDefaults}, over raw sockets. The expected
 * framing is Go 1.26.8 net/http's: a finished body of at most 2048 bytes ({@code bufferBeforeChunkingSize}) gets
 * {@code Content-Length}, a longer one is chunked (also on {@code Connection: close}); an unread
 * {@code Expect: 100-continue} body, 256 KiB or more of an unread {@code Content-Length} body, or a chunked body with
 * data left after a 256 KiB + 1 drain closes the connection; a small unread body keeps it. The dispatcher's async
 * routes write after the filter chain has returned, which the {@code /async-*} routes reproduce.
 */
class GoServerRulesTest {

    private static final int SMALL = 2048;
    private static final int LARGE = 2049;

    private static WebServer web;
    private static int port;

    @BeforeAll
    static void start() {
        TomcatServletWebServerFactory factory = new TomcatServletWebServerFactory(0);
        factory.setAddress(InetAddress.getLoopbackAddress());
        factory.setRegisterDefaultServlet(false);
        factory.addConnectorCustomizers(GoTomcatDefaults::customize);
        web = factory.getWebServer(context -> {
            GoServerRules.install(context);
            var registration = context.addServlet("routes", new Routes());
            registration.setAsyncSupported(true);
            registration.addMapping("/");
        });
        web.start();
        port = web.getPort();
    }

    @AfterAll
    static void stop() {
        if (web != null) {
            web.stop();
        }
    }

    @Test
    void finishedBodyUpTo2048BytesKeepsContentLength() throws IOException {
        Reply keep = exchange(get("/sync/" + SMALL, false), true);
        assertEquals(200, keep.status);
        assertEquals(String.valueOf(SMALL), keep.header("content-length"));
        assertNull(keep.header("transfer-encoding"));
        assertEquals(SMALL, keep.body.length);
        assertEquals(200, keep.follow, "keep-alive connection serves the next request");

        Reply close = exchange(get("/sync/" + SMALL, true), false);
        assertEquals(String.valueOf(SMALL), close.header("content-length"));
        assertEquals("close", close.header("connection"));
        assertTrue(close.closed);
    }

    @Test
    void bodyOver2048BytesIsChunkedAlsoOnClose() throws IOException {
        Reply keep = exchange(get("/sync/" + LARGE, false), true);
        assertEquals("chunked", keep.header("transfer-encoding"));
        assertNull(keep.header("content-length"));
        assertEquals(LARGE, keep.body.length);
        assertEquals(200, keep.follow);

        Reply close = exchange(get("/sync/" + LARGE, true), false);
        assertEquals("chunked", close.header("transfer-encoding"), "Tomcat alone would delimit by the close");
        assertNull(close.header("content-length"));
        assertEquals("close", close.header("connection"));
        assertEquals(LARGE, close.body.length);
        assertTrue(close.closed);
    }

    @Test
    void asyncBodyIsSettledWhenTheHandlerFlushes() throws IOException {
        Reply small = exchange(get("/async-flush/" + SMALL, false), true);
        assertEquals(String.valueOf(SMALL), small.header("content-length"));
        assertNull(small.header("transfer-encoding"));
        assertEquals(SMALL, small.body.length);
        assertEquals(200, small.follow);

        Reply large = exchange(get("/async-flush/" + LARGE, false), true);
        assertEquals("chunked", large.header("transfer-encoding"));
        assertEquals(LARGE, large.body.length);
    }

    @Test
    void asyncCompleteWithoutFlushStillWritesTheHeldBody() throws IOException {
        Reply reply = exchange(get("/async-complete/100", false), true);
        assertEquals(200, reply.status);
        assertEquals("100", reply.header("content-length"));
        assertEquals(100, reply.body.length);
        assertEquals(200, reply.follow);
    }

    @Test
    void smallUnreadBodyKeepsTheConnection() throws IOException {
        Reply reply = exchange(post("/sync/10", 8, false), true);
        assertEquals(200, reply.status);
        assertNull(reply.header("connection"));
        assertEquals(200, reply.follow);
    }

    @Test
    void unreadBodyOf256KiBCloses() throws IOException {
        Reply reply = exchange(post("/sync/10", 256 * 1024, false), false);
        assertEquals(200, reply.status);
        assertEquals("close", reply.header("connection"));
        assertTrue(reply.closed);

        Reply below = exchange(post("/sync/10", 256 * 1024 - 1, false), false);
        assertNull(below.header("connection"), "Go closes only at maxPostHandlerReadBytes or more");
    }

    @Test
    void unreadExpectBodyClosesWithoutAnInterim100() throws IOException {
        Reply reply = exchange(post("/sync/10", 4, true), false);
        assertFalse(reply.saw100);
        assertEquals(200, reply.status);
        assertEquals("close", reply.header("connection"));
        assertTrue(reply.closed);
    }

    @Test
    void chunkedBodyIsDrainedUpTo256KiB() throws IOException {
        Reply small = exchange(chunked("/sync/10", 100), true);
        assertNull(small.header("connection"));
        assertEquals(200, small.follow);

        Reply large = exchange(chunked("/sync/10", 256 * 1024 + 2), false);
        assertEquals("close", large.header("connection"));
        assertTrue(large.closed);
    }

    @Test
    void writerBodyLeftUnflushedIsWritten() throws IOException {
        Reply reply = exchange(get("/writer/100", false), true);
        assertEquals(200, reply.status);
        assertEquals("100", reply.header("content-length"));
        assertEquals(100, reply.body.length);
        assertEquals(200, reply.follow);
    }

    /**
     * {@code getWriter()} followed by {@code sendError} keeps the error status, and a body written before the
     * {@code sendError} is handled the same way whether it went through the writer or the stream.
     */
    @Test
    void sendErrorAfterTheWriterKeepsTheErrorStatus() throws IOException {
        Reply bare = exchange(get("/writer-error/0", false), true);
        assertEquals(404, bare.status, "the writer's flush must not commit the reply");
        assertEquals(200, bare.follow);

        Reply viaWriter = exchange(get("/writer-error/7", false), true);
        Reply viaStream = exchange(get("/stream-error/7", false), true);
        assertEquals(viaStream.status, viaWriter.status);
        assertEquals(withoutDate(viaStream.headers), withoutDate(viaWriter.headers));
        assertArrayEquals(viaStream.body, viaWriter.body);
        // A written body fixes the status, as Go's first Write does: the held 7 bytes settle as the whole 200 reply.
        assertEquals(200, viaWriter.status);
        assertEquals("7", viaWriter.header("content-length"));
        assertEquals(7, viaWriter.body.length);
        assertEquals(viaStream.follow, viaWriter.follow);
    }

    /** control-api's chunk-extension limit (D-10) and head limit (AM11), on a connector the test builds. */
    @Test
    void connectorTakesControlApisLimits() {
        Connector connector = new Connector("HTTP/1.1");
        GoTomcatDefaults.customize(connector);
        AbstractHttp11Protocol<?> http11 = (AbstractHttp11Protocol<?>) connector.getProtocolHandler();
        assertEquals(4092, http11.getMaxExtensionSize());
        assertEquals(8192, http11.getMaxTrailerSize());
        assertEquals(65536, http11.getMaxHttpRequestHeaderSize());
    }

    /**
     * {@code /sync/N}, {@code /async-flush/N} and {@code /async-complete/N} write N bytes and never read the body.
     * {@code /writer/N} writes N characters through {@code getWriter()} and returns without a flush.
     * {@code /writer-error/N} and {@code /stream-error/N} write N bytes through the writer or the stream (none for
     * N = 0, but the writer is still obtained) and then call {@code sendError(404)}.
     */
    private static final class Routes extends HttpServlet {
        @Override
        protected void service(HttpServletRequest request, HttpServletResponse response) throws IOException {
            String[] parts = request.getRequestURI().split("/");
            byte[] body = new byte[Integer.parseInt(parts[2])];
            Arrays.fill(body, (byte) 'a');
            switch (parts[1]) {
                case "sync" -> {
                    response.setContentType("text/plain");
                    response.getOutputStream().write(body);
                }
                case "async-flush", "async-complete" -> {
                    AsyncContext async = request.startAsync();
                    boolean flush = "async-flush".equals(parts[1]);
                    Thread.ofVirtual().start(() -> {
                        try {
                            Thread.sleep(50);
                            response.setContentType("text/plain");
                            response.getOutputStream().write(body);
                            if (flush) {
                                response.flushBuffer();
                            }
                        } catch (IOException | InterruptedException ignored) {
                            // The test reads the reply.
                        } finally {
                            async.complete();
                        }
                    });
                }
                case "writer" -> {
                    response.setContentType("text/plain");
                    response.getWriter().write("a".repeat(body.length));
                }
                case "writer-error" -> {
                    response.setContentType("text/plain");
                    response.getWriter().write("a".repeat(body.length));
                    response.sendError(404);
                }
                case "stream-error" -> {
                    response.setContentType("text/plain");
                    response.getOutputStream().write(body);
                    response.sendError(404);
                }
                default -> response.sendError(404);
            }
        }
    }

    private static byte[] get(String path, boolean close) {
        return ascii("GET " + path + " HTTP/1.1\r\nHost: localhost\r\n" + (close ? "Connection: close\r\n" : "")
                + "\r\n");
    }

    private static byte[] post(String path, int size, boolean expect) {
        byte[] head = ascii("POST " + path + " HTTP/1.1\r\nHost: localhost\r\nContent-Length: " + size + "\r\n"
                + (expect ? "Expect: 100-continue\r\n" : "") + "\r\n");
        byte[] out = Arrays.copyOf(head, head.length + size);
        Arrays.fill(out, head.length, out.length, (byte) 'b');
        return out;
    }

    private static byte[] chunked(String path, int size) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.writeBytes(ascii("POST " + path + " HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n"));
        int left = size;
        while (left > 0) {
            int n = Math.min(left, 8192);
            out.writeBytes(ascii(Integer.toHexString(n) + "\r\n"));
            byte[] data = new byte[n];
            Arrays.fill(data, (byte) 'c');
            out.writeBytes(data);
            out.writeBytes(ascii("\r\n"));
            left -= n;
        }
        out.writeBytes(ascii("0\r\n\r\n"));
        return out.toByteArray();
    }

    private static Map<String, String> withoutDate(Map<String, String> headers) {
        Map<String, String> copy = new LinkedHashMap<>(headers);
        copy.remove("date");
        return copy;
    }

    private static byte[] ascii(String text) {
        return text.getBytes(StandardCharsets.US_ASCII);
    }

    private record Reply(int status, boolean saw100, Map<String, String> headers, byte[] body, boolean closed,
            int follow) {
        String header(String name) {
            return headers.get(name);
        }
    }

    /**
     * Writes the request while reading (a large body must not fill the window first), reads one reply, then either
     * sends a {@code GET /sync/1} on the same socket ({@code follow}) or checks for the server's close.
     */
    private static Reply exchange(byte[] request, boolean follow) throws IOException {
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress(InetAddress.getLoopbackAddress(), port), 3000);
            socket.setSoTimeout(10_000);
            Thread writer = Thread.ofVirtual().start(() -> {
                try {
                    socket.getOutputStream().write(request);
                    socket.getOutputStream().flush();
                } catch (IOException ignored) {
                    // The server may close once it has decided.
                }
            });
            InputStream in = socket.getInputStream();
            boolean saw100 = false;
            int status;
            Map<String, String> headers;
            for (;;) {
                String line = line(in);
                status = Integer.parseInt(line.split(" ")[1]);
                headers = headers(in);
                if (status != 100) {
                    break;
                }
                saw100 = true;
            }
            byte[] body = body(in, headers);
            try {
                writer.join(10_000);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            if (follow) {
                socket.getOutputStream().write(get("/sync/1", true));
                socket.getOutputStream().flush();
                String next = line(in);
                int nextStatus = next.isEmpty() ? -1 : Integer.parseInt(next.split(" ")[1]);
                return new Reply(status, saw100, headers, body, false, nextStatus);
            }
            socket.setSoTimeout(2000);
            boolean closed;
            try {
                closed = in.read() < 0;
            } catch (SocketTimeoutException e) {
                closed = false;
            } catch (IOException e) {
                closed = true;
            }
            return new Reply(status, saw100, headers, body, closed, -1);
        }
    }

    private static String line(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (;;) {
            int b = in.read();
            if (b < 0 || b == '\n') {
                break;
            }
            if (b != '\r') {
                out.write(b);
            }
        }
        return out.toString(StandardCharsets.ISO_8859_1);
    }

    private static Map<String, String> headers(InputStream in) throws IOException {
        Map<String, String> headers = new LinkedHashMap<>();
        for (;;) {
            String line = line(in);
            if (line.isEmpty()) {
                return headers;
            }
            int colon = line.indexOf(':');
            headers.put(line.substring(0, colon).trim().toLowerCase(Locale.ROOT), line.substring(colon + 1).trim());
        }
    }

    private static byte[] body(InputStream in, Map<String, String> headers) throws IOException {
        if ("chunked".equalsIgnoreCase(headers.get("transfer-encoding"))) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            for (;;) {
                int size = Integer.parseInt(line(in).trim(), 16);
                if (size == 0) {
                    while (!line(in).isEmpty()) {
                        // trailer fields
                    }
                    return out.toByteArray();
                }
                out.writeBytes(in.readNBytes(size));
                line(in);
            }
        }
        String length = headers.get("content-length");
        return length == null ? in.readAllBytes() : in.readNBytes(Integer.parseInt(length));
    }
}
