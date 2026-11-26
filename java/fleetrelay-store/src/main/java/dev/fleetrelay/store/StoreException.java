package dev.fleetrelay.store;

/**
 * An infrastructure error the Go store wraps as {@code fmt.Errorf("postgres: %w", err)} ({@code mapFK} for anything
 * that is not {@code pgx.ErrNoRows}). It is not a domain error, so the HTTP layer maps it to 500 as in Go.
 */
public final class StoreException extends RuntimeException {

    public StoreException(String message, Throwable cause) {
        super(message, cause);
    }

    /** {@code fmt.Errorf("postgres: %w", err)}. */
    static StoreException postgres(Throwable cause) {
        return new StoreException("postgres: " + cause.getMessage(), cause);
    }
}
