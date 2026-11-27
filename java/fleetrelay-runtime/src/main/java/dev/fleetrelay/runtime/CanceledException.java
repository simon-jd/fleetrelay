package dev.fleetrelay.runtime;

/**
 * Go's {@code context.Canceled}. The message is {@code context canceled}.
 * {@link Ctx#CANCELED} is the sentinel {@code err} and plain-{@code cancel} cause.
 */
public final class CanceledException extends RuntimeException {

    public CanceledException(Throwable cause) {
        super("context canceled", cause, false, false);
    }
}
