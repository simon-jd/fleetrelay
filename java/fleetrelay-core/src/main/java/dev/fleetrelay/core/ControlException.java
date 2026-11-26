package dev.fleetrelay.core;

/**
 * A domain error: one of Go's sentinel errors, optionally wrapped with detail ({@code fmt.Errorf("%w: ...")}).
 *
 * <p>{@link #getMessage()} equals Go's {@code err.Error()}, e.g. {@code "invalid request: payload must be JSON"} or
 * {@code "invalid command state transition: SUCCEEDED -> FAILED"}. {@link #is(ErrorKind)} is {@code errors.Is}.
 * Any other exception escaping the service/store is an "internal error" (HTTP 500), as in Go.
 *
 * <p>Stack traces are not captured: like Go's sentinels these are expected control-flow results (conflicts, stale
 * fences), produced on hot paths.
 */
public final class ControlException extends RuntimeException {

    private final ErrorKind kind;

    private ControlException(ErrorKind kind, String message) {
        super(message, null, false, false);
        this.kind = kind;
    }

    /** The bare sentinel, e.g. {@code control.ErrStaleLease}. */
    public static ControlException of(ErrorKind kind) {
        return new ControlException(kind, kind.message());
    }

    /** {@code fmt.Errorf("%w: <detail>", sentinel)}. */
    public static ControlException wrap(ErrorKind kind, String detail) {
        return new ControlException(kind, kind.message() + ": " + detail);
    }

    public ErrorKind kind() {
        return kind;
    }

    /** {@code errors.Is(err, sentinel)}. */
    public boolean is(ErrorKind other) {
        return kind == other;
    }

    /** {@code errors.Is(t, sentinel)} for an arbitrary throwable. */
    public static boolean is(Throwable t, ErrorKind kind) {
        return t instanceof ControlException ce && ce.kind == kind;
    }

    /** HTTP status {@code writeErr} would choose for {@code t} (500 for anything that is not a domain error). */
    public static int httpStatus(Throwable t) {
        return t instanceof ControlException ce ? ce.kind.httpStatus() : 500;
    }

    /** Body text {@code writeErr} would choose for {@code t} ({@code "internal error"} for non-domain errors). */
    public static String httpMessage(Throwable t) {
        return t instanceof ControlException ce ? ce.kind.httpMessage(ce.getMessage()) : "internal error";
    }
}
