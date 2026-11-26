package dev.fleetrelay.core;

/** {@code control.Presence}: whether a device currently has a live gateway session. */
@FunctionalInterface
public interface Presence {

    /** The default used when Go's {@code NewService} receives a nil presence. */
    Presence ALWAYS_ONLINE = deviceId -> true;

    boolean online(String deviceId) throws Exception;
}
