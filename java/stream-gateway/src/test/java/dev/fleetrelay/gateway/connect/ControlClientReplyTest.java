package dev.fleetrelay.gateway.connect;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.sun.net.httpserver.HttpServer;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.gateway.delivery.DeliveryLoop;
import dev.fleetrelay.runtime.Ctx;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * {@code ControlClient.getCommand} reads a 2xx body the way {@code json.Decoder} does: the first value, no size cap.
 */
@Timeout(60)
class ControlClientReplyTest {

    private static final String OPERATOR = "operator-token";
    private static final int ONE_MIB = 1 << 20;

    private HttpServer server;
    private final List<Seen> seen = new ArrayList<>();
    private final AtomicInteger statusCode = new AtomicInteger(200);
    private volatile byte[] body = new byte[0];

    @BeforeEach
    void start() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.setExecutor(runnable -> {
            Thread thread = new Thread(runnable, "control-client-reply");
            thread.setDaemon(true);
            thread.start();
        });
        server.createContext("/v1/commands/", exchange -> {
            synchronized (seen) {
                seen.add(new Seen(
                        exchange.getRequestMethod(),
                        exchange.getRequestURI().getPath(),
                        exchange.getRequestHeaders().getFirst("Authorization")));
            }
            byte[] payload = body;
            int code = statusCode.get();
            long length = payload.length == 0 ? -1 : payload.length;
            exchange.sendResponseHeaders(code, length);
            if (payload.length > 0) {
                exchange.getResponseBody().write(payload);
            }
            exchange.close();
        });
        server.start();
    }

    @AfterEach
    void stop() {
        if (server != null) {
            server.stop(0);
        }
    }

    @Test
    void angleBracketPayloadOverOneMiB() throws Exception {
        assertLargeRoundTrip("cmd-angles", CommandStatus.SUCCEEDED, "\"" + "<".repeat(175_000) + "\"");
    }

    /**
     * A durable store expands a short exponential into a long digit run. {@code GoJson.read} accepts a number of
     * 10 000 digits and rejects a longer one ({@code StreamReadConstraints.maxNumberLength}), so this row uses that
     * length, repeated until the reply is over 1 MiB. Eight runs of 131 072 digits still fail in that decoder.
     */
    @Test
    void longNumberPayloadOverOneMiB() throws Exception {
        String digits = "1" + "0".repeat(9_999);
        int count = 120;
        StringBuilder payload = new StringBuilder(count * digits.length() + count + 2);
        payload.append('[');
        for (int i = 0; i < count; i++) {
            if (i > 0) {
                payload.append(',');
            }
            payload.append(digits);
        }
        payload.append(']');
        assertLargeRoundTrip("cmd-digits", CommandStatus.FAILED, payload.toString());
    }

    @Test
    void plainStringPayloadOverOneMiB() throws Exception {
        assertLargeRoundTrip("cmd-plain", CommandStatus.ACK_TIMEOUT, "\"" + "a".repeat(ONE_MIB + 32) + "\"");
    }

    @Test
    void smallReplyIsUnchanged() throws Exception {
        Command command = command("cmd-small", CommandStatus.PENDING_TRANSPORT, "{\"keep\":true}", "kept");
        String served = GoJson.write(command);
        assertTrue(served.getBytes(StandardCharsets.UTF_8).length < ONE_MIB);
        serve(200, served);
        assertSame(command, fetch("cmd-small"), served);
    }

    @Test
    void trailingBytesAfterTheFirstValueAreIgnored() throws Exception {
        Command command = command("cmd-trail", CommandStatus.EXPIRED, "{\"n\":1}", "");
        String served = GoJson.write(command);
        serve(200, served + " {\"ignored\":true} junk");
        assertSame(command, fetch("cmd-trail"), served);
    }

    @Test
    void jsonNullReturnsNull() throws Exception {
        serve(200, "null");
        assertNull(fetch("cmd-null"));
        assertRequest("cmd-null");
    }

    @Test
    void emptyBodyThrows() {
        serve(200, "");
        ControlClient.ControlCallException failure = assertThrows(
                ControlClient.ControlCallException.class, () -> fetch("cmd-empty"));
        assertTrue(failure.getMessage().contains(": EOF"), failure.getMessage());
        assertRequest("cmd-empty");
    }

    /** Go's Decoder skips leading white space and then reports {@code EOF}, as for an empty body. */
    @Test
    void whiteSpaceOnlyBodyThrows() {
        serve(200, " \n\t");
        ControlClient.ControlCallException failure = assertThrows(
                ControlClient.ControlCallException.class, () -> fetch("cmd-blank"));
        assertTrue(failure.getMessage().endsWith(": EOF"), failure.getMessage());
        assertRequest("cmd-blank");
    }

    /**
     * Go decodes each invalid byte inside a string as one U+FFFD ({@code utf8.DecodeRune} reports size 1): the cut
     * sequence {@code E2 82} gives two, {@code FF} one, and the surrogate encoding {@code ED A0 80} three. Go 1.26.8
     * decoding this body into {@code control.Command} gives exactly {@code detail} below and status
     * {@code SUCCEEDED}. The JDK's UTF-8 decoder would give one U+FFFD for {@code E2 82}.
     */
    @Test
    void invalidUtf8InsideStringsBecomesOneReplacementPerByte() throws Exception {
        Command command = command("cmd-utf8", CommandStatus.SUCCEEDED, "{}", "INVALID-UTF8");
        byte[] template = GoJson.write(command).getBytes(StandardCharsets.UTF_8);
        byte[] marker = "INVALID-UTF8".getBytes(StandardCharsets.US_ASCII);
        byte[] invalid = {'a', (byte) 0xE2, (byte) 0x82, 'b', (byte) 0xFF, 'c', (byte) 0xED, (byte) 0xA0, (byte) 0x80,
            'd'};
        body = replace(template, marker, invalid);
        statusCode.set(200);
        Command got = fetch("cmd-utf8");
        assertNotNull(got);
        assertEquals(CommandStatus.SUCCEEDED, got.status());
        assertEquals("cmd-utf8", got.id());
        assertEquals("a��b�c���d", got.resultDetail());
        assertRequest("cmd-utf8");
    }

    /**
     * A first value that is not a JSON object is an error in Go ({@code *json.UnmarshalTypeError} for an array,
     * string, number or bool; {@code unexpected EOF} for a value cut short), so the entry is not retired. Here the
     * call throws, which {@code retireIfTerminal} swallows. An array holding a terminal command is not unwrapped.
     */
    @Test
    void valueThatIsNotACommandThrows() {
        for (String reply : List.of("[]", "[{\"command_id\":\"x\",\"status\":\"SUCCEEDED\"}]", "\"SUCCEEDED\"", "5",
                "true", "{\"command_id\":\"t\",\"status\":\"EXP")) {
            serve(200, reply);
            assertThrows(ControlClient.ControlCallException.class, () -> fetch("cmd-shape"), reply);
            assertRequest("cmd-shape");
        }
    }

    /** {@code {}} decodes without error in Go into a zero command whose empty status is not terminal. */
    @Test
    void emptyObjectIsNotTerminal() throws Exception {
        serve(200, "{}");
        Command got = fetch("cmd-zero");
        assertNotNull(got);
        assertFalse(DeliveryLoop.terminalForUi(got.status()), String.valueOf(got.status()));
        assertRequest("cmd-zero");
    }

    @Test
    void non2xxBodyIsCutAt4096Bytes() {
        byte[] error = new byte[4096 + 64];
        Arrays.fill(error, (byte) 'x');
        error[4096] = 'Z';
        body = error;
        statusCode.set(500);
        ControlClient.ControlCallException failure = assertThrows(
                ControlClient.ControlCallException.class, () -> fetch("cmd-err"));
        String message = failure.getMessage();
        assertTrue(message.startsWith("control-api 500 "), message);
        int marker = message.indexOf(": ");
        assertTrue(marker > 0, message);
        String text = message.substring(marker + 2);
        assertEquals(4096, text.getBytes(StandardCharsets.UTF_8).length, message);
        assertEquals("x".repeat(4096), text);
        assertRequest("cmd-err");
    }

    @Test
    void requestCarriesBearerAndCommandPath() throws Exception {
        Command command = command("cmd-auth", CommandStatus.DISPATCHED, "{}", "");
        serve(200, GoJson.write(command));
        assertNotNull(fetch("cmd-auth"));
        assertRequest("cmd-auth");
    }

    private void assertLargeRoundTrip(String id, CommandStatus status, String payload) throws Exception {
        Command command = command(id, status, payload, "");
        String served = GoJson.write(command);
        byte[] bytes = served.getBytes(StandardCharsets.UTF_8);
        assertTrue(bytes.length > ONE_MIB, "reply bytes " + bytes.length);
        serve(200, served);
        assertSame(command, fetch(id), served);
    }

    private Command fetch(String id) throws Exception {
        String base = "http://127.0.0.1:" + server.getAddress().getPort();
        ControlClient client = new ControlClient(base, "internal-token", OPERATOR);
        return client.getCommand(Ctx.background(), id);
    }

    private void assertRequest(String id) {
        Seen last;
        synchronized (seen) {
            assertTrue(!seen.isEmpty(), "no request");
            last = seen.get(seen.size() - 1);
        }
        assertEquals("GET", last.method());
        assertEquals("/v1/commands/" + id, last.path());
        assertEquals("Bearer " + OPERATOR, last.authorization());
    }

    private void assertSame(Command expected, Command got, String served) {
        assertNotNull(got);
        assertEquals(expected.id(), got.id());
        assertEquals(expected.idempotencyKey(), got.idempotencyKey());
        assertEquals(expected.operatorId(), got.operatorId());
        assertEquals(expected.deviceId(), got.deviceId());
        assertEquals(expected.leaseId(), got.leaseId());
        assertEquals(expected.deviceSequence(), got.deviceSequence());
        assertEquals(expected.leaseEpoch(), got.leaseEpoch());
        assertEquals(expected.type(), got.type());
        assertEquals(expected.status(), got.status());
        assertEquals(expected.deliveryPolicy(), got.deliveryPolicy());
        assertEquals(expected.expiresAt(), got.expiresAt());
        assertEquals(expected.resultDetail(), got.resultDetail());
        assertEquals(expected.createdAt(), got.createdAt());
        assertEquals(expected.updatedAt(), got.updatedAt());
        String compact = GoJson.compact(expected.payload());
        int at = served.indexOf("\"payload\":");
        assertTrue(at >= 0, "served body has no payload");
        assertTrue(served.startsWith(compact, at + "\"payload\":".length()), "served payload");
        byte[] want = compact.getBytes(StandardCharsets.UTF_8);
        byte[] have = got.payload().getBytes(StandardCharsets.UTF_8);
        assertEquals(want.length, have.length, "payload length");
        assertTrue(Arrays.equals(want, have), "payload bytes");
        assertRequest(expected.id());
    }

    private void serve(int code, String text) {
        statusCode.set(code);
        body = text.getBytes(StandardCharsets.UTF_8);
    }

    private static byte[] replace(byte[] text, byte[] marker, byte[] with) {
        for (int i = 0; i + marker.length <= text.length; i++) {
            if (Arrays.equals(text, i, i + marker.length, marker, 0, marker.length)) {
                byte[] out = new byte[text.length - marker.length + with.length];
                System.arraycopy(text, 0, out, 0, i);
                System.arraycopy(with, 0, out, i, with.length);
                System.arraycopy(text, i + marker.length, out, i + with.length, text.length - i - marker.length);
                return out;
            }
        }
        throw new AssertionError("marker not found");
    }

    private static Command command(String id, CommandStatus status, String payload, String detail) {
        return new Command(id, "idem-" + id, "operator-1", "vacuum-1", 7, "lease-1", 3, "PAUSE_TASK", payload,
                DeliveryPolicy.REQUIRE_ONLINE, GoTime.ZERO, status, detail, GoTime.ZERO, GoTime.ZERO);
    }

    private record Seen(String method, String path, String authorization) {}
}
