package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;

import dev.fleetrelay.gateway.connect.ControlClient.ControlCallException;
import dev.fleetrelay.runtime.Ctx;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Future;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/**
 * F09 decode-error path, replayed from Go ({@code envelopegen}, a verbatim copy of main.go:295-350 and 369-458).
 * Decode columns are compared field by field through both entry points (binary always; text when the input is
 * valid UTF-8). Session rows go through {@code ConsoleHandler.handleMessage}, the production entry point, with
 * the same stubs as the generator; reply frames and POST bodies must equal Go's bytes.
 */
class EnvelopeReplayTest {

    @Test
    void decodeColumnsMatchGo() {
        List<JsonNode> rows = GoFixtures.rows("envelope-decode.jsonl");
        for (JsonNode row : rows) {
            String id = GoFixtures.str(row, "id");
            byte[] input = GoFixtures.hex(row, "input_hex");
            check(id + "/binary", row, EnvelopeDecoder.decode(GoUtf8.sanitize(input)));
            if (row.get("text_ok").asBoolean()) {
                check(id + "/text", row, EnvelopeDecoder.decode(
                        new String(input, StandardCharsets.UTF_8).getBytes(StandardCharsets.UTF_8)));
            }
        }
    }

    private static void check(String id, JsonNode row, EnvelopeDecoder.Envelope e) {
        assertEquals(row.get("err").asBoolean(), e.err(), id + " err");
        assertEquals(row.get("sv").asLong(), e.schemaVersion(), id + " sv");
        assertEquals(GoFixtures.str(row, "message_id_hex"), hex(e.messageId()), id + " message_id");
        assertEquals(GoFixtures.str(row, "type_hex"), hex(e.type()), id + " type");
        assertEquals(GoFixtures.str(row, "device_id_hex"), hex(e.deviceId()), id + " device_id");
        byte[] goPayload = GoFixtures.hex(row, "payload_hex");
        assertEquals(GoFixtures.hexOf(GoUtf8.sanitize(goPayload)), e.payload() == null ? "" : GoFixtures.hexOf(e.payload()),
                id + " payload");
        assertEquals(GoFixtures.str(row, "token_hex"), hex(AuthToken.extract(e.payload())), id + " token");
        String goWith = GoFixtures.str(row, "with_device");
        if (!e.err()) {
            String javaWith;
            try {
                javaWith = GoFixtures.hexOf(GoMapJson.withDevice(e.payload(), e.deviceId()));
            } catch (GoMapJson.DeviceIdRequired required) {
                javaWith = "ERR";
            }
            assertEquals(goWith.equals("PANIC") ? "ERR" : goWith, javaWith, id + " withDevice");
        }
    }

    private static String hex(String s) {
        return GoFixtures.hexOf(s.getBytes(StandardCharsets.UTF_8));
    }

    /** The generator's stubs: every control-api call is recorded and fails with Go's sentinel error text. */
    static final class StubControl implements ConsoleControl {
        final List<String> posts = new ArrayList<>();
        final List<String> gets = new ArrayList<>();

        @Override
        public <T> T post(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type) {
            posts.add(path + " " + GoFixtures.hexOf(body) + " " + actorId + " " + actorRole);
            throw new ControlCallException("STUB-POST-SENTINEL");
        }

        @Override
        public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
            gets.add(path + " Bearer " + bearerToken);
            throw new ControlCallException("STUB-GET-SENTINEL");
        }
    }

    /** A sink that is never called: the replay drains the outbound queue instead of starting the writer. */
    static class NoSink implements SessionSink {
        @Override
        public Future<Void> sendAsync(String text) {
            throw new AssertionError("no writer in the replay");
        }

        @Override
        public void close(int code, String reason) throws IOException {
            throw new AssertionError("no writer in the replay");
        }

        @Override
        public void setLong(String property, long value) {}

        @Override
        public Object property(String property) {
            return null;
        }

        @Override
        public long asyncSendTimeout() {
            return -1;
        }

        @Override
        public int maxTextBuffer() {
            return 8192;
        }

        @Override
        public int maxBinaryBuffer() {
            return 8192;
        }
    }

    @Test
    void sessionsReplyWithGoBytes() throws Exception {
        List<JsonNode> rows = GoFixtures.rows("envelope-session.jsonl");
        for (JsonNode row : rows) {
            String id = GoFixtures.str(row, "id");
            StubControl control = new StubControl();
            ConsoleSession session = new ConsoleSession("replay", new NoSink(), control, "dev-operator-token",
                    "dev-viewer-token");
            // Through the production handler (design §2): Spring delivers whole messages to handleMessage.
            ConsoleHandler handler = new ConsoleHandler(control, "dev-operator-token", "dev-viewer-token");
            java.util.Map<String, Object> attributes = new java.util.HashMap<>();
            attributes.put(ConsoleSession.ATTRIBUTE, session);
            org.springframework.web.socket.WebSocketSession spring = ConsoleUnitTest.withAttributes(attributes);
            try {
                for (JsonNode frame : row.get("frames")) {
                    byte[] bytes = GoFixtures.hex(frame, "hex");
                    if (GoFixtures.str(frame, "op").equals("text")) {
                        handler.handleMessage(spring, new org.springframework.web.socket.TextMessage(
                                new String(bytes, StandardCharsets.UTF_8), true));
                    } else {
                        handler.handleMessage(spring, new org.springframework.web.socket.BinaryMessage(
                                ByteBuffer.wrap(bytes), true));
                    }
                }
                assertEquals(ConsoleSession.Kind.OPEN, session.phase().kind(), id + " no fault");
                List<String> replies = new ArrayList<>();
                byte[] f;
                while ((f = session.outbound().pollReliable()) != null) {
                    replies.add(new String(f, StandardCharsets.UTF_8));
                }
                List<String> expected = new ArrayList<>();
                for (JsonNode r : row.get("replies_hex")) {
                    expected.add(new String(java.util.HexFormat.of().parseHex(r.asString()), StandardCharsets.UTF_8));
                }
                assertEquals(expected, replies, id + " replies");
                List<String> goPosts = new ArrayList<>();
                for (JsonNode p : row.get("posts")) {
                    goPosts.add(GoFixtures.str(p, "path") + " " + GoFixtures.str(p, "body_hex") + " "
                            + GoFixtures.str(p, "actor_id") + " " + GoFixtures.str(p, "actor_role"));
                }
                assertEquals(goPosts, control.posts, id + " posts");
                List<String> goGets = new ArrayList<>();
                for (JsonNode g : row.get("gets")) {
                    goGets.add(GoFixtures.str(g, "path") + " " + GoFixtures.str(g, "authorization"));
                }
                assertEquals(goGets, control.gets, id + " gets");
            } finally {
                session.closed();
            }
        }
    }

}
