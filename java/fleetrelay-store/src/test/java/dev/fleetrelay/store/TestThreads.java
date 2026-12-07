package dev.fleetrelay.store;

import java.util.List;

/**
 * Test-side view of the thread model ({@code fleetrelay.threads}). Tests that start a "request-like" caller (the
 * thread a service would run a store call on) take it from {@link #callerThread()}: a virtual thread in the default
 * mode, as before, and a platform thread in platform mode, where the services' request threads are platform.
 */
final class TestThreads {

    private TestThreads() {
    }

    /** A builder for a request-like caller thread of the JVM's thread model. */
    static Thread.Builder callerThread() {
        return StoreThreads.mode().isVirtual() ? Thread.ofVirtual() : Thread.ofPlatform().daemon();
    }

    /** {@code -Dfleetrelay.threads=<value>} for a child JVM when this JVM has the property, else nothing. */
    static List<String> forwardedProperty() {
        String value = System.getProperty(StoreThreads.PROPERTY);
        return value == null ? List.of() : List.of("-D" + StoreThreads.PROPERTY + "=" + value);
    }
}
