package dev.fleetrelay.controlapi;

import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.memory.MemoryStore;
import dev.fleetrelay.runtime.GoDns;
import dev.fleetrelay.store.PgBounds;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.store.StoreThreads;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.Map;

/**
 * {@code cmd/control-api/main.go}. Startup failures log Go's message and stop with {@link Runtime#halt}, which, like
 * {@code os.Exit}, runs no shutdown hooks. No signal handler is installed: SIGTERM ends the JVM with 143, as it ends
 * the Go binary (AM2), and {@code server stopped} is logged only for a listen failure.
 */
public final class ControlApiMain {

    private ControlApiMain() {}

    public static void main(String[] args) {
        // Go resolves a name on every dial; drop the JDK's 10 s negative lookup cache before any lookup.
        GoDns.noNegativeCache();
        // fleetrelay.threads: an unknown value is an IllegalStateException here, before any store, Redis or
        // listener call; it reaches the JVM's uncaught-exception handler, which exits 1.
        StoreThreads.mode();
        // Go has no locale. Jackson's case-insensitive property matching and every String.toLowerCase() without a
        // locale would otherwise follow the JVM default (Turkish folds U+0130 to i, so "device_\u0130d" would bind).
        Locale.setDefault(Locale.ROOT);
        GoConfig env = GoConfig.system();
        String databaseUrl = env.optional("DATABASE_URL");
        Store store;
        if (!databaseUrl.isEmpty()) {
            try {
                store = PostgresStore.open(databaseUrl, storeBounds());
            } catch (Throwable e) {
                Slog.error("postgres unavailable", "error", message(e));
                Runtime.getRuntime().halt(1);
                return;
            }
        } else {
            Slog.warn("using in-memory store; state is not durable");
            store = new MemoryStore();
        }
        RedisPresence redis = null;
        String redisAddr = env.optional("REDIS_ADDR");
        if (!redisAddr.isEmpty()) {
            redis = new RedisPresence(redisAddr);
        } else if (!databaseUrl.isEmpty()) {
            Slog.error("REDIS_ADDR is required with durable mode to enforce REQUIRE_ONLINE");
            Runtime.getRuntime().halt(1);
            return;
        }
        Store finalStore = store;
        RedisPresence finalRedis = redis;
        Wiring.ReadyCheck ready = () -> {
            finalStore.ping();
            if (finalRedis != null) {
                finalRedis.ping();
            }
        };
        Map<String, byte[]> raw = GoBytes.rawEnvironment();
        Wiring.Tokens tokens = new Wiring.Tokens(
                rawOr(raw, "INTERNAL_SHARED_TOKEN", "dev-internal-only"),
                rawOr(raw, "DEV_OPERATOR_TOKEN", "dev-operator-token"),
                rawOr(raw, "DEV_VIEWER_TOKEN", "dev-viewer-token"));
        String addr = env.str("HTTP_ADDR", ":8080");
        Slog.info("control-api listening", "addr", addr);
        try {
            ListenAddress listen = ListenAddress.parse(addr);
            ControlApiApplication.start(new Wiring(store, redis, ready, tokens, listen));
        } catch (Throwable e) {
            Slog.error("server stopped", "error", message(e));
            Runtime.getRuntime().halt(1);
        }
    }

    /**
     * The store bounds of control-api's pool: {@link PgBounds#fromSystemProperties()}, which is {@link PgBounds#DEFAULT}
     * in production. The store bounds every store call, its login and its connect executor (FU-4). The per-request
     * {@code StoreBound} of D-30 stays in {@link ControlRouter} as the outer bound on DEVICES and COMMANDS only,
     * counted from the start of the
     * handler; {@link ControlRouter#STORE_BOUND_PROPERTY} sets only that one.
     */
    static PgBounds storeBounds() {
        return PgBounds.fromSystemProperties();
    }

    /** {@code env(key, fallback)} on the raw environment bytes: unset or empty is the fallback. */
    static byte[] rawOr(Map<String, byte[]> raw, String key, String fallback) {
        byte[] value = raw.get(key);
        return value == null || value.length == 0 ? fallback.getBytes(StandardCharsets.UTF_8) : value;
    }

    static String message(Throwable e) {
        Throwable root = e;
        while (root.getCause() != null && root.getCause() != root) {
            root = root.getCause();
        }
        String text = root.getMessage() == null ? root.toString() : root.getMessage();
        return root == e ? text : e.getMessage() + ": " + text;
    }
}
