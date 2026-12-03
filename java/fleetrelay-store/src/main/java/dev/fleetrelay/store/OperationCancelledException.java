package dev.fleetrelay.store;

/**
 * Go's {@code context.Canceled}: the Java port models a cancelled context as an interrupted calling thread. Cancel
 * means interrupting the virtual thread inside the call. A platform thread blocked in a socket read or write does not
 * see the interrupt; the store's own bounds ({@link PgBounds}) end such a call instead.
 *
 * <p>The store checks the interrupt flag before touching the database and leaves the flag set.
 */
public final class OperationCancelledException extends RuntimeException {

    /** {@code context.Canceled.Error()}. */
    public static final String MESSAGE = "context canceled";

    public OperationCancelledException() {
        this(null);
    }

    public OperationCancelledException(Throwable cause) {
        super(MESSAGE, cause, false, false);
    }

    static void check() {
        if (Thread.currentThread().isInterrupted()) {
            throw new OperationCancelledException();
        }
    }
}
