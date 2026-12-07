package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.GatewayThreads;
import dev.fleetrelay.gateway.ThreadModel;
import java.util.UUID;
import java.util.function.Consumer;
import java.util.function.UnaryOperator;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.web.socket.BinaryMessage;
import org.springframework.web.socket.CloseStatus;
import org.springframework.web.socket.PongMessage;
import org.springframework.web.socket.TextMessage;
import org.springframework.web.socket.WebSocketSession;
import org.springframework.web.socket.handler.AbstractWebSocketHandler;

/**
 * Native Spring handler for {@code /ws}: text and binary, partial messages, no STOMP. Every callback catches
 * {@link Throwable} and routes it to {@link ConsoleSession#fault}; a callback that threw would make Spring's adapter
 * close with 1011 from the container thread, a second closer next to the writer.
 */
public final class ConsoleHandler extends AbstractWebSocketHandler {

    private static final Logger LOG = LoggerFactory.getLogger(ConsoleHandler.class);

    private final ConsoleControl control;
    private final String operatorToken;
    private final String viewerToken;
    private final GatewayThreads threads;

    /** A handler in the default thread model. */
    public ConsoleHandler(ConsoleControl control, String operatorToken, String viewerToken) {
        this(control, operatorToken, viewerToken, new GatewayThreads(ThreadModel.VIRTUAL, null));
    }

    /** {@code threads} is the gateway's thread model; each session's writer and watchers follow it. */
    public ConsoleHandler(ConsoleControl control, String operatorToken, String viewerToken, GatewayThreads threads) {
        this.control = control;
        this.operatorToken = operatorToken;
        this.viewerToken = viewerToken;
        this.threads = threads;
    }

    @Override
    public boolean supportsPartialMessages() {
        return true;
    }

    @Override
    public void afterConnectionEstablished(WebSocketSession session) {
        ConsoleSession console = null;
        try {
            SessionSink sink = SessionSink.tomcat(session);
            UnaryOperator<SessionSink> wrapper = ConsoleHooks.sinkWrapper;
            if (wrapper != null) {
                sink = wrapper.apply(sink);
            }
            ConsoleControl client = ConsoleHooks.control != null ? ConsoleHooks.control : control;
            String id = UUID.randomUUID().toString().replace("-", "").substring(0, 12);
            console = new ConsoleSession(id, sink, client, operatorToken, viewerToken, threads);
            session.getAttributes().put(ConsoleSession.ATTRIBUTE, console);
            ConsoleHooks.LIVE.put(id, console);
            console.start();
            Consumer<ConsoleSession> hook = ConsoleHooks.afterEstablished;
            if (hook != null) {
                hook.accept(console);
            }
        } catch (Throwable failure) {
            fault(session, console, failure);
        }
    }

    @Override
    protected void handleTextMessage(WebSocketSession session, TextMessage message) {
        ConsoleSession console = console(session);
        try {
            if (console != null) {
                console.onText(message.getPayload(), message.isLast());
            }
        } catch (Throwable failure) {
            fault(session, console, failure);
        }
    }

    @Override
    protected void handleBinaryMessage(WebSocketSession session, BinaryMessage message) {
        ConsoleSession console = console(session);
        try {
            if (console != null) {
                console.onBinary(message.getPayload(), message.isLast());
            }
        } catch (Throwable failure) {
            fault(session, console, failure);
        }
    }

    @Override
    protected void handlePongMessage(WebSocketSession session, PongMessage message) {
        // Go ignores pongs.
    }

    @Override
    public void handleTransportError(WebSocketSession session, Throwable exception) {
        ConsoleSession console = console(session);
        try {
            if (console != null) {
                console.transportError(exception);
            }
        } catch (Throwable failure) {
            LOG.warn("ws transport error handling failed", failure);
        }
    }

    @Override
    public void afterConnectionClosed(WebSocketSession session, CloseStatus status) {
        ConsoleSession console = console(session);
        try {
            if (console != null) {
                console.closed();
            }
        } catch (Throwable failure) {
            LOG.warn("ws close handling failed", failure);
        }
    }

    private static ConsoleSession console(WebSocketSession session) {
        try {
            return (ConsoleSession) session.getAttributes().get(ConsoleSession.ATTRIBUTE);
        } catch (Throwable failure) {
            return null;
        }
    }

    private static void fault(WebSocketSession session, ConsoleSession console, Throwable failure) {
        try {
            if (console != null) {
                console.fault(failure);
            } else {
                LOG.warn("ws.handler.fault before the session existed", failure);
                SessionSink sink = SessionSink.tomcat(session);
                sink.setLong(SessionSink.BLOCKING_SEND_TIMEOUT, 0L);
                sink.close(1000, "");
            }
        } catch (Throwable ignored) {
            // Never let a callback throw.
        }
    }
}
