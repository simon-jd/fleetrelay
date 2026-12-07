package dev.fleetrelay.store;

/**
 * The thread model selected by the JVM system property {@code fleetrelay.threads} ({@link StoreThreads#mode()}).
 * {@link #VIRTUAL} is the default and the behaviour when the property is unset; {@link #PLATFORM} is a Java-only
 * experiment variant that runs the HTTP request threads of control-api and the dispatcher on bounded platform pools.
 */
public enum ThreadModel {
    VIRTUAL,
    PLATFORM;

    public boolean isVirtual() {
        return this == VIRTUAL;
    }
}
