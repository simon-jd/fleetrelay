package dev.fleetrelay.runtime;

/**
 * Go's {@code context.DeadlineExceeded}. The message is {@code context deadline exceeded}.
 * {@link Ctx#DEADLINE_EXCEEDED} is the sentinel for both {@code err} and {@code cause}.
 */
public final class DeadlineExceededException extends RuntimeException {

    public DeadlineExceededException(Throwable cause) {
        super("context deadline exceeded", cause, false, false);
    }
}
