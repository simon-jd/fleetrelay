package dev.fleetrelay.store;

import java.util.Objects;
import java.util.function.Supplier;

/**
 * Reader of the JVM system property {@code fleetrelay.threads} for the store, control-api and the dispatcher, and the
 * fixed platform-mode pool sizes of those services. Unset or {@code virtual} selects {@link ThreadModel#VIRTUAL} (the
 * default, unchanged behaviour); {@code platform} selects {@link ThreadModel#PLATFORM}; any other value, including the
 * empty string and other letter case, is rejected with an {@link IllegalStateException} so the service refuses to
 * start. The property is parsed on the first call and a valid value is cached for the life of the JVM; an invalid
 * value is rejected again on every call (never an {@code ExceptionInInitializerError}). No environment variable is
 * read.
 */
public final class StoreThreads {

    /** The JVM system property that selects the thread model. */
    public static final String PROPERTY = "fleetrelay.threads";

    /** control-api's platform-mode Tomcat pool: at least the 18 requests its tests hold at once, with room for more. */
    public static final int CONTROL_API_TOMCAT_THREADS = 32;

    /** The dispatcher's platform-mode HTTP executor (its external Tomcat executor). */
    public static final int DISPATCHER_HTTP_THREADS = 8;

    /** The dispatcher's platform-mode pool for the asynchronous /readyz and /metrics workers. */
    public static final int DISPATCHER_PROBE_THREADS = 8;

    private static final Reader SYSTEM = new Reader(() -> System.getProperty(PROPERTY));

    private StoreThreads() {
    }

    /** The JVM's thread model: parsed once from {@code fleetrelay.threads}, then cached. */
    public static ThreadModel mode() {
        return SYSTEM.get();
    }

    /**
     * Parses one property value: {@code null} and {@code virtual} are {@link ThreadModel#VIRTUAL}, {@code platform}
     * is {@link ThreadModel#PLATFORM}, anything else is an {@link IllegalStateException}.
     */
    public static ThreadModel parse(String value) {
        if (value == null || value.equals("virtual")) {
            return ThreadModel.VIRTUAL;
        }
        if (value.equals("platform")) {
            return ThreadModel.PLATFORM;
        }
        throw new IllegalStateException("fleetrelay.threads must be virtual or platform, got \"" + value + "\"");
    }

    /** Parses its source on the first successful call and caches the result; an invalid value is never cached. */
    static final class Reader {
        private final Supplier<String> source;
        private volatile ThreadModel cached;

        Reader(Supplier<String> source) {
            this.source = Objects.requireNonNull(source);
        }

        ThreadModel get() {
            ThreadModel model = cached;
            if (model == null) {
                synchronized (this) {
                    model = cached;
                    if (model == null) {
                        model = parse(source.get());
                        cached = model;
                    }
                }
            }
            return model;
        }
    }
}
