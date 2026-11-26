package dev.fleetrelay.store;

/**
 * Go's {@code context.Canceled}: the Java port models a cancelled context as an interrupted calling thread. The
 * store checks the interrupt flag before touching the database and leaves the flag set.
 */
public final class OperationCancelledException extends RuntimeException {

    /** {@code context.Canceled.Error()}. */
    public static final String MESSAGE = "context canceled";

    public OperationCancelledException() {
        super(MESSAGE, null, false, false);
    }

    static void check() {
        if (Thread.currentThread().isInterrupted()) {
            throw new OperationCancelledException();
        }
    }
}
