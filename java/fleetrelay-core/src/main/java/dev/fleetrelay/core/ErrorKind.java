package dev.fleetrelay.core;

/**
 * The sentinel errors of {@code internal/control/model.go:10-22}. The message is Go's {@code err.Error()} text and
 * must not change: control-api echoes it in 400/409 bodies.
 *
 * <p>{@link #httpStatus()} and {@link #httpMessage(String)} reproduce {@code writeErr}
 * ({@code internal/controlhttp/server.go:138-155}).
 */
public enum ErrorKind {
    CONFLICT("control lease is held by another operator", 409),
    FORBIDDEN("operation is not permitted", 403),
    INVALID("invalid request", 400),
    NOT_FOUND("resource not found", 404),
    OFFLINE("device is offline", 422),
    STALE_LEASE("stale control lease", 409),
    STALE_SESSION("stale device session", 409),
    EXPIRED("command has expired", 400),
    INVALID_STATE("invalid command state transition", 409),
    UNAVAILABLE("dependency unavailable", 503),
    ACK_CONFLICT("ack conflicts with terminal result", 409);

    private final String message;
    private final int httpStatus;

    ErrorKind(String message, int httpStatus) {
        this.message = message;
        this.httpStatus = httpStatus;
    }

    /** Go's sentinel text, e.g. {@code "stale control lease"}. */
    public String message() {
        return message;
    }

    /** Status code chosen by {@code writeErr}. */
    public int httpStatus() {
        return httpStatus;
    }

    /**
     * The {@code {"error": ...}} text chosen by {@code writeErr}: the full (possibly wrapped) error text for 400/409,
     * fixed texts for 403/404/422/503.
     */
    public String httpMessage(String fullErrorText) {
        return switch (this) {
            case FORBIDDEN -> "forbidden";
            case NOT_FOUND -> "not found";
            case OFFLINE -> "device is offline";
            case UNAVAILABLE -> "dependency unavailable";
            default -> fullErrorText;
        };
    }
}
