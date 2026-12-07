package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.core.memory.MemoryStore;
import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executor;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import org.apache.coyote.ProtocolHandler;
import org.apache.tomcat.util.threads.VirtualThreadExecutor;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.boot.Banner;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.tomcat.TomcatProtocolHandlerCustomizer;
import org.springframework.boot.tomcat.TomcatWebServer;
import org.springframework.boot.web.server.context.WebServerApplicationContext;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.core.env.ConfigurableEnvironment;
import org.springframework.core.env.PropertySource;

/**
 * P5-3, control-api's switched site (C1): the thread model reaches Tomcat's request executor, the default mode is the
 * old application, and the platform mode's pool is external, bounded, prestarted, daemon and shut down without an
 * interrupt.
 */
class ControlApiThreadsTest {

    private static final String VIRTUAL_KEY = "spring.threads.virtual.enabled";

    @AfterEach
    void clear() {
        System.clearProperty(VIRTUAL_KEY);
    }

    private static Wiring wiring() {
        MemoryStore store = new MemoryStore();
        return new Wiring(store, null, store::ping, RawHttp.DEV_TOKENS, ListenAddress.parse("127.0.0.1:0"));
    }

    private static ProtocolHandler handler(ControlApiApplication.Running app) {
        TomcatWebServer server = (TomcatWebServer) ((WebServerApplicationContext) app.context()).getWebServer();
        return server.getTomcat().getConnector().getProtocolHandler();
    }

    private static List<String> sourceNames(ConfigurableApplicationContext context) {
        List<String> names = new ArrayList<>();
        for (PropertySource<?> source : ((ConfigurableEnvironment) context.getEnvironment()).getPropertySources()) {
            names.add(source.getName());
        }
        return names;
    }

    /** The application exactly as {@code ControlApiApplication.start} built it before the switch existed. */
    private static ConfigurableApplicationContext unchangedStart(Wiring wiring) {
        SpringApplication app = new SpringApplication(ControlApiApplication.class);
        app.setRegisterShutdownHook(false);
        app.setBannerMode(Banner.Mode.OFF);
        app.setLogStartupInfo(false);
        app.addInitializers(ctx -> ctx.getBeanFactory().registerSingleton("wiring", wiring));
        return app.run();
    }

    @Test
    void unsetPropertyMeansVirtual() {
        assertThat(System.getProperty(StoreThreads.PROPERTY)).isNull();
        assertThat(StoreThreads.mode()).isEqualTo(ThreadModel.VIRTUAL);
    }

    @Test
    void defaultModeKeepsBootsVirtualExecutorAndAddsNothing() throws Exception {
        List<String> unchanged;
        try (ConfigurableApplicationContext context = unchangedStart(wiring())) {
            unchanged = sourceNames(context);
        }
        try (ControlApiApplication.Running app = ControlApiApplication.start(wiring(), ThreadModel.VIRTUAL)) {
            assertThat(sourceNames(app.context())).isEqualTo(unchanged)
                    .doesNotContain(ControlApiApplication.PLATFORM_THREADS_SOURCE);
            assertThat(app.context().getEnvironment().getProperty(VIRTUAL_KEY)).isEqualTo("true");
            assertThat(app.context().containsBean(ControlApiApplication.PLATFORM_TOMCAT_THREADS_BEAN)).isFalse();
            assertThat(app.context().getBeanNamesForType(ControlApiApplication.PlatformTomcatThreads.class))
                    .isEmpty();
            Executor executor = handler(app).getExecutor();
            assertThat(executor).isInstanceOf(VirtualThreadExecutor.class);
            assertThat(RawHttp.get(app.port(), "/healthz").status()).isEqualTo(200);
        }
    }

    /** An operator's {@code -Dspring.threads.virtual.enabled} still applies in the default mode, as before. */
    @Test
    void defaultModeStillFollowsASystemPropertyOverride() throws Exception {
        System.setProperty(VIRTUAL_KEY, "false");
        try (ControlApiApplication.Running app = ControlApiApplication.start(wiring(), ThreadModel.VIRTUAL)) {
            assertThat(app.context().getEnvironment().getProperty(VIRTUAL_KEY)).isEqualTo("false");
            assertThat(sourceNames(app.context())).doesNotContain(ControlApiApplication.PLATFORM_THREADS_SOURCE);
            assertThat(handler(app).getExecutor()).isNotInstanceOf(VirtualThreadExecutor.class);
            assertThat(app.context().containsBean(ControlApiApplication.PLATFORM_TOMCAT_THREADS_BEAN)).isFalse();
        }
    }

    @Test
    void platformModeGivesTomcatAnExternalPlatformPool() throws Exception {
        ThreadPoolExecutor pool;
        try (ControlApiApplication.Running app = ControlApiApplication.start(wiring(), ThreadModel.PLATFORM)) {
            ConfigurableEnvironment environment = (ConfigurableEnvironment) app.context().getEnvironment();
            // Put first by the initializer; Boot adds "server.ports" in front of it only once the web server runs.
            List<String> names = new ArrayList<>(sourceNames(app.context()));
            names.remove("server.ports");
            assertThat(names.get(0)).isEqualTo(ControlApiApplication.PLATFORM_THREADS_SOURCE);
            assertThat(names.subList(1, names.size())).doesNotContain(ControlApiApplication.PLATFORM_THREADS_SOURCE);
            assertThat(names.indexOf(ControlApiApplication.PLATFORM_THREADS_SOURCE))
                    .isLessThan(names.indexOf("systemProperties"));
            PropertySource<?> platform = environment.getPropertySources()
                    .get(ControlApiApplication.PLATFORM_THREADS_SOURCE);
            assertThat(platform.getProperty(VIRTUAL_KEY)).isEqualTo("false");
            assertThat(environment.getProperty(VIRTUAL_KEY)).isEqualTo("false");

            ControlApiApplication.PlatformTomcatThreads holder = app.context()
                    .getBean(ControlApiApplication.PLATFORM_TOMCAT_THREADS_BEAN,
                            ControlApiApplication.PlatformTomcatThreads.class);
            assertThat(holder).isInstanceOf(TomcatProtocolHandlerCustomizer.class);
            assertThat(Executor.class.isAssignableFrom(ControlApiApplication.PlatformTomcatThreads.class)).isFalse();
            assertThat(app.context().getBeanNamesForType(Executor.class))
                    .doesNotContain(ControlApiApplication.PLATFORM_TOMCAT_THREADS_BEAN);
            assertThat(app.context().getBeanFactory()
                    .getBeanDefinition(ControlApiApplication.PLATFORM_TOMCAT_THREADS_BEAN).getDestroyMethodName())
                    .isEqualTo("shutdown");

            pool = holder.pool();
            assertThat(handler(app).getExecutor()).isSameAs(pool);
            assertThat(pool.getCorePoolSize()).isEqualTo(StoreThreads.CONTROL_API_TOMCAT_THREADS).isEqualTo(32);
            assertThat(pool.getMaximumPoolSize()).isEqualTo(32);
            assertThat(pool.getPoolSize()).as("prestarted").isEqualTo(32);
            Thread probe = pool.getThreadFactory().newThread(() -> { });
            assertThat(probe.isVirtual()).isFalse();
            assertThat(probe.isDaemon()).isTrue();
            assertThat(probe.getName()).startsWith("http-pt-");

            // The request runs on one of the pool's platform threads.
            List<Thread> poolThreads = Thread.getAllStackTraces().keySet().stream()
                    .filter(t -> t.getName().startsWith("http-pt-")).toList();
            assertThat(poolThreads).hasSizeGreaterThanOrEqualTo(32).allMatch(Thread::isDaemon)
                    .noneMatch(Thread::isVirtual);
            assertThat(RawHttp.get(app.port(), "/healthz").status()).isEqualTo(200);
            long until = System.nanoTime() + 5_000_000_000L;
            while (pool.getCompletedTaskCount() == 0 && System.nanoTime() < until) {
                Thread.sleep(10);
            }
            assertThat(pool.getCompletedTaskCount()).as("tasks Tomcat ran on the pool").isPositive();
            assertThat(pool.isShutdown()).isFalse();
        }
        assertThat(pool.isShutdown()).as("destroy method ran").isTrue();
        assertThat(pool.awaitTermination(5, java.util.concurrent.TimeUnit.SECONDS)).isTrue();
    }

    @Test
    void platformPoolsDestroyMethodInterruptsNoRunningRequest() throws Exception {
        ControlApiApplication.PlatformTomcatThreads holder = new ControlApiApplication.PlatformTomcatThreads();
        ThreadPoolExecutor pool = holder.pool();
        CountDownLatch running = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        AtomicBoolean interrupted = new AtomicBoolean();
        AtomicBoolean completed = new AtomicBoolean();
        try {
            pool.execute(() -> {
                running.countDown();
                try {
                    release.await(10, TimeUnit.SECONDS);
                    completed.set(true);
                } catch (InterruptedException e) {
                    interrupted.set(true);
                }
            });
            assertThat(running.await(5, TimeUnit.SECONDS)).as("request running on the pool").isTrue();
            holder.shutdown();
            assertThat(pool.isShutdown()).as("destroy method shut the pool down").isTrue();
            Thread.sleep(100);
            assertThat(interrupted).as("running request interrupted by the destroy method").isFalse();
            assertThat(pool.isTerminated()).as("destroy method does not end a running request").isFalse();
            release.countDown();
            assertThat(pool.awaitTermination(5, TimeUnit.SECONDS)).isTrue();
            assertThat(completed).as("running request completed normally").isTrue();
            assertThat(interrupted).isFalse();
        } finally {
            release.countDown();
            pool.shutdownNow();
        }
    }
}
