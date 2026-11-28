package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.relay.Outbound;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * The only caller of Tomcat send and close for one session (Go's writer goroutine, main.go:361-368, plus the close
 * at 454-456). Nothing interrupts this thread: an interrupt reaching Tomcat's blocking send semaphore turns into a
 * 1001 close. The interrupt status is cleared before every send and close anyway.
 *
 * <p>Data frames go through the async remote with no send timeout, like Go's {@code c.Write(ctx)}. The 5 s close
 * budget is enforced here: when the in-flight frame finishes in time, the close frame follows it; otherwise the
 * transport is aborted without writing a byte.
 */
final class SessionWriter {

    private static final Logger LOG = LoggerFactory.getLogger(SessionWriter.class);
    static final long POLL_MS = 50;
    static final long CLOSE_TIMEOUT_MS = 5000;

    private final ConsoleSession session;
    private final SessionSink sink;
    private final Outbound outbound;
    private Future<Void> pending;
    private volatile long lastSendDoneNanos;
    private volatile int interruptsCleared;
    private volatile int abortsWithSendInFlight;

    SessionWriter(ConsoleSession session, SessionSink sink, Outbound outbound) {
        this.session = session;
        this.sink = sink;
        this.outbound = outbound;
    }

    void run() {
        try {
            sink.setLong(SessionSink.BLOCKING_SEND_TIMEOUT, CLOSE_TIMEOUT_MS);
            sink.setLong(SessionSink.ABNORMAL_SESSION_CLOSE_SEND_TIMEOUT, CLOSE_TIMEOUT_MS);
            sink.setLong(SessionSink.SESSION_CLOSE_TIMEOUT, CLOSE_TIMEOUT_MS);
            loop();
        } catch (Throwable failure) {
            LOG.warn("ws writer failed session={}", session.id(), failure);
            session.fault(failure);
            abortTransport();
        }
    }

    private void loop() {
        while (true) {
            ConsoleSession.Phase phase = session.phase();
            switch (phase.kind()) {
                case ENDED -> {
                    return;
                }
                case ABORTING -> {
                    abortTransport();
                    return;
                }
                case CLOSING -> {
                    closeStep(phase);
                    return;
                }
                default -> {}
            }
            java.util.function.Consumer<ConsoleSession> gate = ConsoleHooks.beforeWriterPoll;
            if (gate != null) {
                gate.accept(session);
            }
            byte[] frame;
            try {
                frame = outbound.pollReliable(POLL_MS, TimeUnit.MILLISECONDS);
            } catch (InterruptedException interrupted) {
                interrupted();
                continue;
            }
            if (frame == null || !session.open()) {
                continue;
            }
            clearInterrupt();
            Future<Void> sent;
            try {
                sent = sink.sendAsync(new String(frame, StandardCharsets.UTF_8));
            } catch (RuntimeException failure) {
                sendFailed(failure);
                return;
            }
            pending = sent;
            if (!awaitSend()) {
                return;
            }
        }
    }

    /** Waits for the pending send while the phase is OPEN. Returns false when the writer must stop. */
    private boolean awaitSend() {
        while (true) {
            try {
                pending.get(POLL_MS, TimeUnit.MILLISECONDS);
                pending = null;
                lastSendDoneNanos = System.nanoTime();
                return true;
            } catch (TimeoutException slow) {
                if (!session.open()) {
                    return true; // the loop handles CLOSING, ABORTING or ENDED with the send still pending
                }
            } catch (ExecutionException failure) {
                pending = null;
                sendFailed(failure.getCause());
                return false;
            } catch (InterruptedException interrupted) {
                interrupted();
            }
        }
    }

    private void sendFailed(Throwable failure) {
        LOG.debug("ws send failed session={}", session.id(), failure);
        session.sendFailed();
        abortTransport();
    }

    /** CLOSING: the in-flight frame, then the close frame within the budget; otherwise abort. */
    private void closeStep(ConsoleSession.Phase closing) {
        if (pending != null) {
            long remaining = closing.deadlineNanos() - System.nanoTime();
            boolean done = false;
            if (remaining > 0) {
                try {
                    pending.get(remaining, TimeUnit.NANOSECONDS);
                    done = true;
                    lastSendDoneNanos = System.nanoTime();
                } catch (TimeoutException late) {
                    done = false;
                } catch (ExecutionException failure) {
                    pending = null;
                    sendFailed(failure.getCause());
                    return;
                } catch (InterruptedException interrupted) {
                    interrupted();
                }
            }
            if (!done) {
                abortTransport();
                return;
            }
            pending = null;
        }
        long remainingMs = Math.max(1, TimeUnit.NANOSECONDS.toMillis(closing.deadlineNanos() - System.nanoTime()));
        try {
            sink.setLong(SessionSink.ABNORMAL_SESSION_CLOSE_SEND_TIMEOUT, remainingMs);
            clearInterrupt();
            sink.close(closing.code(), closing.reason());
        } catch (Exception failure) {
            LOG.debug("ws close failed session={}", session.id(), failure);
        }
    }

    /**
     * Close the transport without writing a byte (Go's {@code CloseNow}). A 1000 close uses the blocking send timeout,
     * which is set to 0 first: with a send in flight the message semaphore cannot be taken and Tomcat closes the
     * socket; if the semaphore is free (no send, or between the parts of a long message) the zero timeout fails the
     * write before any byte. Either way the pending future fails and no close frame reaches the wire.
     */
    void abortTransport() {
        try {
            if (pending != null && !pending.isDone()) {
                abortsWithSendInFlight++;
            }
            sink.setLong(SessionSink.BLOCKING_SEND_TIMEOUT, 0L);
            clearInterrupt();
            sink.close(1000, "");
        } catch (Exception failure) {
            LOG.debug("ws abort close session={}", session.id(), failure);
        }
        if (pending != null) {
            try {
                pending.get(1, TimeUnit.SECONDS);
            } catch (Exception ignored) {
                if (!pending.isDone()) {
                    LOG.warn("ws.close.future_stuck session={}", session.id());
                }
            }
            pending = null;
        }
    }

    /** Clears a pending interrupt before a send or close; counts it (nothing should interrupt this thread). */
    private void clearInterrupt() {
        if (Thread.interrupted()) {
            interruptsCleared++;
        }
    }

    /** An InterruptedException already cleared the flag; count it as well. */
    private void interrupted() {
        interruptsCleared++;
        clearInterrupt();
    }

    long lastSendDoneNanos() {
        return lastSendDoneNanos;
    }

    /** Aborts that found a send still in flight (test view: g8 must abort mid-message). */
    int abortsWithSendInFlight() {
        return abortsWithSendInFlight;
    }

    int interruptsCleared() {
        return interruptsCleared;
    }
}
