package dev.fleetrelay.gateway.ws;

import jakarta.websocket.CloseReason;
import jakarta.websocket.Session;
import java.io.IOException;
import java.util.concurrent.Future;
import org.springframework.web.socket.adapter.NativeWebSocketSession;
import org.springframework.web.socket.WebSocketSession;

/**
 * Every Tomcat send and close of a console session goes through this interface, and only the session's writer
 * thread calls it. Tests wrap it ({@link ConsoleHooks#sinkWrapper}) to check that rule.
 */
public interface SessionSink {

    String BLOCKING_SEND_TIMEOUT = "org.apache.tomcat.websocket.BLOCKING_SEND_TIMEOUT";
    String ABNORMAL_SESSION_CLOSE_SEND_TIMEOUT = "org.apache.tomcat.websocket.ABNORMAL_SESSION_CLOSE_SEND_TIMEOUT";
    String SESSION_CLOSE_TIMEOUT = "org.apache.tomcat.websocket.SESSION_CLOSE_TIMEOUT";

    /** Native async text send. The future fails when the transport is gone. */
    Future<Void> sendAsync(String text);

    void close(int code, String reason) throws IOException;

    /** Tomcat reads these per-session properties only as {@link Long}. */
    void setLong(String property, long value);

    Object property(String property);

    long asyncSendTimeout();

    int maxTextBuffer();

    int maxBinaryBuffer();

    /** The native Tomcat session behind a Spring session. */
    static SessionSink tomcat(WebSocketSession session) {
        Session nativeSession = ((NativeWebSocketSession) session).getNativeSession(Session.class);
        return new Tomcat(nativeSession);
    }

    final class Tomcat implements SessionSink {
        private final Session session;

        Tomcat(Session session) {
            this.session = session;
        }

        @Override
        public Future<Void> sendAsync(String text) {
            return session.getAsyncRemote().sendText(text);
        }

        @Override
        public void close(int code, String reason) throws IOException {
            session.close(new CloseReason(CloseReason.CloseCodes.getCloseCode(code), reason));
        }

        @Override
        public void setLong(String property, long value) {
            session.getUserProperties().put(property, Long.valueOf(value));
        }

        @Override
        public Object property(String property) {
            return session.getUserProperties().get(property);
        }

        @Override
        public long asyncSendTimeout() {
            return session.getAsyncRemote().getSendTimeout();
        }

        @Override
        public int maxTextBuffer() {
            return session.getMaxTextMessageBufferSize();
        }

        @Override
        public int maxBinaryBuffer() {
            return session.getMaxBinaryMessageBufferSize();
        }
    }
}
