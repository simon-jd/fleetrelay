package dev.fleetrelay.gateway;

/**
 * The thread model selected by the JVM system property {@code fleetrelay.threads} ({@link GatewayThreads#mode()}).
 * {@link #VIRTUAL} is the default and the behaviour when the property is unset; {@link #PLATFORM} is a Java-only
 * experiment variant that runs gRPC handling and HTTP on bounded platform pools.
 */
public enum ThreadModel {
    VIRTUAL,
    PLATFORM;

    public boolean isVirtual() {
        return this == VIRTUAL;
    }
}
