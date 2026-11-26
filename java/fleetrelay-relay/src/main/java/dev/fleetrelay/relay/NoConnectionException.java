package dev.fleetrelay.relay;

/** {@code relay.ErrNoConnection}: the registry has no connection for the device. */
public final class NoConnectionException extends RuntimeException {

    /** Go's {@code ErrNoConnection.Error()}. */
    public static final String MESSAGE = "device has no local connection";

    private static final long serialVersionUID = 1L;

    public NoConnectionException() {
        super(MESSAGE, null, false, false);
    }
}
