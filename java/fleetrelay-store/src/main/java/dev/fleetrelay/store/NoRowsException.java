package dev.fleetrelay.store;

/**
 * {@code pgx.ErrNoRows} where the Go store returns it unmapped (for example {@code TransitionCommand} on an unknown
 * command, or the {@code device_counters} update in {@code CreateCommand}). Not a domain error: HTTP 500, as in Go.
 */
public final class NoRowsException extends RuntimeException {

    /** pgx's {@code ErrNoRows.Error()}. */
    public static final String MESSAGE = "no rows in result set";

    public NoRowsException() {
        super(MESSAGE, null, false, false);
    }
}
