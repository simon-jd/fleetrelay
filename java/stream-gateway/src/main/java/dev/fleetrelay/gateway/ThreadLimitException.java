package dev.fleetrelay.gateway;

import java.util.concurrent.RejectedExecutionException;

/**
 * Platform mode only: no session thread could be started, because the permit budget is used up or the JVM could not
 * create the thread. Callers turn it into their existing rejection path; it is never thrown in the default mode.
 */
public final class ThreadLimitException extends RejectedExecutionException {

    private static final long serialVersionUID = 1L;

    public ThreadLimitException(String message) {
        super(message);
    }

    public ThreadLimitException(String message, Throwable cause) {
        super(message, cause);
    }
}
