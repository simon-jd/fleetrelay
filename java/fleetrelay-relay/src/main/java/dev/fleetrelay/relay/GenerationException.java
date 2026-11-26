package dev.fleetrelay.relay;

/** {@code relay.ErrGeneration}: the route's generation is not the connection that was loaded. */
public final class GenerationException extends RuntimeException {

    /** Go's {@code ErrGeneration.Error()}. */
    public static final String MESSAGE = "target session generation is stale";

    private static final long serialVersionUID = 1L;

    public GenerationException() {
        super(MESSAGE, null, false, false);
    }
}
