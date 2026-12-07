package dev.fleetrelay.gateway.support;

/**
 * Forwards {@code fleetrelay.threads} to a child gateway JVM only when the test JVM has it, so a default-mode run
 * starts its children exactly as before and the platform-mode execution starts them in platform mode.
 */
public final class ThreadModelOpts {

    private ThreadModelOpts() {
    }

    /** {@code -Dfleetrelay.threads=<value>} when the test JVM has the property, otherwise empty. */
    public static String option() {
        String value = System.getProperty("fleetrelay.threads");
        return value == null ? "" : "-Dfleetrelay.threads=" + value;
    }

    /** {@link #option()} as a single-quoted shell word followed by a space, or empty. */
    public static String shellWord() {
        String option = option();
        if (option.isEmpty()) {
            return "";
        }
        return "'" + option.replace("'", "'\\''") + "' ";
    }
}
