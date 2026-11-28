package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.gateway.delivery.DeliveryLoop;
import dev.fleetrelay.relay.SlowConsumerException;
import dev.fleetrelay.runtime.Ctx;
import java.time.Duration;
import java.time.Instant;
import java.util.Objects;

/**
 * Go {@code watchCommand} (main.go:320-350). A 200 ms ticker with Go's one-slot channel (a GET that overruns is
 * followed by one immediate GET; other missed ticks are dropped); the deadline {@code expires_at + 10s} is checked
 * between GETs; a GET error continues; a status change is pushed with the GET's {@code device_id}; a failed push
 * returns; a UI-terminal status returns. The bearer token is the one captured when the watcher started.
 */
final class WatchLoop implements Runnable {

    static final long TICK_NANOS = 200_000_000L;

    /** Where status frames go. The session implementation drops them once the session is not OPEN. */
    interface Sink {
        /** Returns false or throws {@link SlowConsumerException} when the push failed. */
        boolean push(byte[] frame);
    }

    private final Sink sink;
    private final ConsoleControl control;
    private final Ctx ctx;
    private final String token;
    private final Command command;
    private volatile long droppedNanos;

    WatchLoop(ConsoleSession session, ConsoleControl control, Ctx ctx, String token, Command command) {
        this(session::pushStrict, control, ctx, token, command);
    }

    WatchLoop(Sink sink, ConsoleControl control, Ctx ctx, String token, Command command) {
        this.sink = sink;
        this.control = control;
        this.ctx = ctx;
        this.token = token;
        this.command = command;
    }

    /** When the push that stopped this watcher failed; 0 when no push failed. */
    long droppedNanos() {
        return droppedNanos;
    }

    @Override
    public void run() {
        Instant deadlineAt = command.expiresAt().instant().plusSeconds(10);
        long startNanos = System.nanoTime();
        long untilDeadline;
        try {
            untilDeadline = Duration.between(Instant.now(), deadlineAt).toNanos();
        } catch (ArithmeticException overflow) {
            untilDeadline = deadlineAt.isBefore(Instant.now()) ? -1 : Long.MAX_VALUE / 4;
        }
        if (untilDeadline <= 0) {
            return;
        }
        long deadlineNanos = startNanos + untilDeadline;
        CommandStatus last = command.status();
        long consumed = 0; // index of the last tick taken from the one-slot channel
        while (true) {
            if (ctx.isDone()) {
                return;
            }
            long now = System.nanoTime();
            long fired = (now - startNanos) / TICK_NANOS; // ticks that have fired so far
            if (fired <= consumed) {
                long nextTick = startNanos + (consumed + 1) * TICK_NANOS;
                long wake = Math.min(nextTick, deadlineNanos);
                if (wake - now > 0) {
                    try {
                        if (ctx.awaitDone(Duration.ofNanos(wake - now))) {
                            return;
                        }
                    } catch (InterruptedException interrupted) {
                        return;
                    }
                }
                if (System.nanoTime() - deadlineNanos >= 0) {
                    return;
                }
                continue;
            }
            if (now - deadlineNanos >= 0) {
                return;
            }
            consumed = fired;
            Command current;
            try {
                current = control.get(ctx, "/v1/commands/" + command.id(), token, Command.class);
            } catch (RuntimeException getFailed) {
                continue;
            }
            current = ConsoleSession.orZero(current);
            if (!Objects.equals(current.status(), last)) {
                boolean pushed;
                try {
                    pushed = sink.push(ConsoleSession.frame("command.status", current.deviceId(), current));
                } catch (SlowConsumerException full) {
                    pushed = false;
                }
                if (!pushed) {
                    droppedNanos = System.nanoTime();
                    return;
                }
                last = current.status();
            }
            if (DeliveryLoop.terminalForUi(current.status())) {
                return;
            }
        }
    }
}
