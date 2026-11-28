package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.gateway.GatewayEnvironment;
import java.lang.reflect.Proxy;
import java.nio.ByteBuffer;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.springframework.web.socket.BinaryMessage;
import org.springframework.web.socket.CloseStatus;
import org.springframework.web.socket.TextMessage;
import org.springframework.web.socket.WebSocketSession;

/** Handler callbacks never throw (V3-3), token defaults (D9), the read-limit reason. */
class ConsoleUnitTest {

    /** A Spring session whose every method throws. */
    static WebSocketSession broken() {
        return (WebSocketSession) Proxy.newProxyInstance(ConsoleUnitTest.class.getClassLoader(),
                new Class<?>[] {WebSocketSession.class}, (proxy, method, args) -> {
                    throw new IllegalStateException("broken session: " + method.getName());
                });
    }

    /** A Spring session that only has attributes. */
    static WebSocketSession withAttributes(Map<String, Object> attributes) {
        return (WebSocketSession) Proxy.newProxyInstance(ConsoleUnitTest.class.getClassLoader(),
                new Class<?>[] {WebSocketSession.class}, (proxy, method, args) -> {
                    if (method.getName().equals("getAttributes")) {
                        return attributes;
                    }
                    throw new IllegalStateException("unexpected call: " + method.getName());
                });
    }

    /** A console session whose every handler entry point throws. */
    static final class ThrowingSession extends ConsoleSession {
        ThrowingSession(SessionSink sink) {
            super("throwing", sink, new EnvelopeReplayTest.StubControl(), "a", "b");
        }

        @Override
        void onText(String chunk, boolean last) {
            throw new IllegalStateException("onText");
        }

        @Override
        void onBinary(ByteBuffer chunk, boolean last) {
            throw new AssertionError("onBinary");
        }

        @Override
        void transportError(Throwable failure) {
            throw new IllegalStateException("transportError");
        }

        @Override
        void closed() {
            throw new IllegalStateException("closed");
        }
    }

    /** A sink that accepts the abort's property writes and close. */
    static final class QuietSink extends EnvelopeReplayTest.NoSink {
        final java.util.List<String> closes = new java.util.ArrayList<>();

        @Override
        public void close(int code, String reason) {
            closes.add(code + " " + reason);
        }
    }

    @Test
    void callbacksNeverThrowWhenTheSessionThrows() {
        ConsoleHandler handler = new ConsoleHandler(new EnvelopeReplayTest.StubControl(), "a", "b");
        Map<String, Object> attributes = new java.util.HashMap<>();
        QuietSink sink = new QuietSink();
        ThrowingSession console = new ThrowingSession(sink);
        attributes.put(ConsoleSession.ATTRIBUTE, console);
        WebSocketSession session = withAttributes(attributes);
        assertDoesNotThrow(() -> handler.handleMessage(session, new TextMessage("{}")));
        assertEquals(ConsoleSession.Kind.ABORTING, console.phase().kind(), "a text fault aborts");
        ThrowingSession binaryConsole = new ThrowingSession(new QuietSink());
        attributes.put(ConsoleSession.ATTRIBUTE, binaryConsole);
        assertDoesNotThrow(() -> handler.handleMessage(session, new BinaryMessage(ByteBuffer.allocate(1))));
        assertEquals(ConsoleSession.Kind.ABORTING, binaryConsole.phase().kind(), "a binary fault (an Error) aborts");
        assertDoesNotThrow(() -> handler.handleTransportError(session, new IllegalStateException("x")));
        assertDoesNotThrow(() -> handler.afterConnectionClosed(session, CloseStatus.NORMAL));
        // No writer was started: the fault aborted the transport itself with the no-byte close.
        assertEquals(java.util.List.of("1000 "), sink.closes);
    }

    @Test
    void callbacksNeverThrowWhenTheSpringSessionIsBroken() {
        ConsoleHandler handler = new ConsoleHandler(new EnvelopeReplayTest.StubControl(), "a", "b");
        WebSocketSession session = broken();
        assertDoesNotThrow(() -> handler.afterConnectionEstablished(session));
        assertDoesNotThrow(() -> handler.handleMessage(session, new TextMessage("{}")));
        assertDoesNotThrow(() -> handler.handleMessage(session, new BinaryMessage(ByteBuffer.allocate(1))));
        assertDoesNotThrow(() -> handler.handleTransportError(session, new IllegalStateException("x")));
        assertDoesNotThrow(() -> handler.afterConnectionClosed(session, CloseStatus.NORMAL));
        assertTrue(handler.supportsPartialMessages());
    }

    @Test
    void emptyTokensFallBackToTheGoDefaults() {
        try {
            GatewayEnvironment.use(GoConfig.of(Map.of("DEV_OPERATOR_TOKEN", "", "DEV_VIEWER_TOKEN", "")));
            GatewayEnvironment environment = new GatewayEnvironment();
            assertEquals("dev-operator-token", environment.operatorToken());
            assertEquals("dev-viewer-token", environment.viewerToken());
        } finally {
            GatewayEnvironment.clear();
        }
    }

    @Test
    void readLimitReasonIsGos() {
        assertEquals("read limited at 1048577 bytes", InboundAssembler.LIMIT_REASON);
        InboundAssembler a = new InboundAssembler();
        assertTrue(a.binary(ByteBuffer.allocate(1 << 20), false).message() == null);
        assertTrue(a.binary(ByteBuffer.allocate(1), true).overflow());
        assertEquals(0, a.text("", true).message().length);
    }
}
