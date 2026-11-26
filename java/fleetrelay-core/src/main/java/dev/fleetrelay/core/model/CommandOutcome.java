package dev.fleetrelay.core.model;

/**
 * The {@code (Command, bool)} pair Go returns with a {@code nil} error. The meaning of {@code flag} depends on the
 * method, exactly as in Go:
 *
 * <ul>
 *   <li>CreateCommand: {@code true} = idempotent duplicate (existing command returned).
 *   <li>TransitionCommand / MarkDispatched / Acknowledge: {@code true} = already in that state (no write).
 *   <li>PrepareOutboxCommand: {@code true} = handled (not deliverable now: already attempted, not pending, or just
 *       expired/cancelled); {@code false} = deliverable.
 *   <li>ResolveAttemptDeadline: {@code true} = status changed.
 * </ul>
 */
public record CommandOutcome(Command command, boolean flag) {

    public static CommandOutcome of(Command command, boolean flag) {
        return new CommandOutcome(command, flag);
    }
}
