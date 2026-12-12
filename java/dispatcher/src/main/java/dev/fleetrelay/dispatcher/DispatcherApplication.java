package dev.fleetrelay.dispatcher;

import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.GoDns;
import dev.fleetrelay.runtime.GoSignal;
import dev.fleetrelay.store.CommandListener;
import dev.fleetrelay.store.DispatcherLeadership;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.store.StartupHandoff;
import dev.fleetrelay.store.StoreThreads;
import java.util.Optional;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.Banner;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.WebApplicationType;
import org.springframework.boot.autoconfigure.SpringBootApplication;

/**
 * Process entry. PostgreSQL, then the advisory lock, then Redis, then HTTP. A missing {@code DATABASE_URL} exits 2.
 * A database or lock failure exits 1. Leadership loss, SIGTERM and an HTTP bind failure exit 0. A worker failure
 * that {@link dev.fleetrelay.runtime.WorkerGroup#shutdown()} rethrows exits 2.
 */
@SpringBootApplication
public class DispatcherApplication {

    private static final Logger LOG = LoggerFactory.getLogger(DispatcherApplication.class);

    public static void main(String[] args) {
        // Go resolves a name on every dial; drop the JDK's 10 s negative lookup cache before any lookup.
        GoDns.noNegativeCache();
        SpringApplication application = new SpringApplication(DispatcherApplication.class);
        application.setWebApplicationType(WebApplicationType.NONE);
        application.setBannerMode(Banner.Mode.OFF);
        application.setLogStartupInfo(false);
        System.exit(run(GoConfig.system()));
    }

    /** {@code uint32(envInt("MAX_DELIVERY_ATTEMPTS", 3))} in a Java {@code int} bit pattern. */
    static int maxAttempts(GoConfig config) {
        return (int) config.dispatcherInt("MAX_DELIVERY_ATTEMPTS", 3);
    }

    static CommandListener.Factory configuredListener(PostgresStore store) {
        return Boolean.getBoolean("fleetrelay.dispatcher.listen-notify") ? store::openCommandListener : null;
    }

    static int run(GoConfig config) {
        GoSignal.Handle signals = GoSignal.notifyContext(Ctx.background());
        StartupHandoff<PostgresStore> storeSlot = new StartupHandoff<>();
        StartupHandoff<DispatcherLeadership> leaderSlot = new StartupHandoff<>();
        PostgresStore db = null;
        // off skips Ctx.call and leaves the open and the acquire on this thread (the startup-context control).
        boolean startupCtx = !"off".equals(System.getProperty("fleetrelay.dispatcher.startup-ctx"));
        try {
            String databaseUrl;
            try {
                // fleetrelay.threads: an unknown value is a configuration error, before any connection or listener.
                StoreThreads.mode();
                databaseUrl = config.required("DATABASE_URL");
            } catch (IllegalStateException e) {
                return 2;
            }
            try {
                if (startupCtx) {
                    signals.ctx().call(() -> {
                        PostgresStore opened = PostgresStore.open(databaseUrl);
                        storeSlot.publish(opened);
                        return opened;
                    });
                } else {
                    PostgresStore opened = PostgresStore.open(databaseUrl);
                    storeSlot.publish(opened);
                }
                db = storeSlot.handOff();
            } catch (Exception e) {
                LOG.error("postgres unavailable", e);
                return 1;
            }
            if (signals.ctx().isDone()) {
                LOG.error("postgres unavailable", signals.ctx().cause());
                return 1;
            }
            final PostgresStore opened = db;
            Optional<DispatcherLeadership> acquired;
            try {
                if (startupCtx) {
                    acquired = signals.ctx().call(() -> {
                        Optional<DispatcherLeadership> got = opened.tryDispatcherLeadership();
                        got.ifPresent(leaderSlot::publish);
                        return got;
                    });
                } else {
                    acquired = opened.tryDispatcherLeadership();
                    acquired.ifPresent(leaderSlot::publish);
                }
            } catch (Exception e) {
                LOG.error("acquire dispatcher leadership", e);
                return 1;
            }
            if (acquired.isEmpty()) {
                LOG.error("another dispatcher is already active");
                return 1;
            }
            RedisOps redis = new LettuceRedisOps(config.str("REDIS_ADDR", "redis:6379"));
            DispatchStore store = DispatchStore.of(db);
            DispatcherHttp.Server http = null;
            try {
                http = DispatcherHttp.start(ListenAddress.parse(config.str("METRICS_ADDR", ":8082")), store, redis);
            } catch (Exception e) {
                LOG.error("dispatcher HTTP stopped", e);
                signals.ctx().cancel();
            }
            DispatcherHttp.Server server = http;
            try {
                DispatcherLeadership lead = leaderSlot.handOff();
                DispatcherLoop.run(signals.ctx(), store, Leadership.of(lead), redis, DispatcherClock.INSTANCE,
                        maxAttempts(config), () -> {
                            if (server != null) {
                                server.shutdown();
                            }
                        }, configuredListener(opened));
                return 0;
            } catch (Throwable thrown) {
                return 2;
            }
        } finally {
            leaderSlot.releaseIfUnhanded(DispatcherLeadership::discard);
            if (db != null) {
                db.close();
            } else {
                storeSlot.releaseIfUnhanded(PostgresStore::close);
            }
            signals.stop();
        }
    }
}
