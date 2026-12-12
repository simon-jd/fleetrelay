package dev.fleetrelay.controlapi;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import jakarta.servlet.DispatcherType;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.net.InetAddress;
import java.net.UnknownHostException;
import java.util.Map;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import org.apache.catalina.connector.ClientAbortException;
import org.apache.coyote.ProtocolHandler;
import org.apache.coyote.http11.AbstractHttp11Protocol;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.Banner;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.SpringBootConfiguration;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.boot.tomcat.TomcatProtocolHandlerCustomizer;
import org.springframework.boot.tomcat.servlet.TomcatServletWebServerFactory;
import org.springframework.boot.web.server.WebServerFactoryCustomizer;
import org.springframework.boot.web.server.context.WebServerApplicationContext;
import org.springframework.boot.web.servlet.FilterRegistrationBean;
import org.springframework.boot.webmvc.autoconfigure.error.ErrorMvcAutoConfiguration;
import org.springframework.cache.caffeine.CaffeineCacheManager;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.support.GenericApplicationContext;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.core.env.MapPropertySource;
import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.ControllerAdvice;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RequestMapping;
import tools.jackson.databind.json.JsonMapper;

/**
 * The Spring Boot configuration shared by the jar and the tests. {@code ErrorMvcAutoConfiguration} is excluded
 * (AM7): Tomcat-internal errors keep Tomcat's own output instead of Boot's {@code /error} JSON.
 */
@SpringBootConfiguration
@EnableAutoConfiguration(exclude = ErrorMvcAutoConfiguration.class)
public class ControlApiApplication {

    /**
     * Chunk-extension limit, counted by Tomcat with the ';': Go's longest chunk-size line (measured at 4094 bytes
     * without the CRLF) minus a 2-digit size.
     */
    static final int MAX_EXTENSION_SIZE = 4092;

    /** Every character Tomcat can relax in a request target; Go accepts all of them. */
    static final String RELAXED_CHARS = "\"<>[\\]^`{|}";

    /** A started service: its context and the bound port. */
    public record Running(ConfigurableApplicationContext context, int port) implements AutoCloseable {
        @Override
        public void close() {
            context.close();
        }
    }

    /** Name of the property source the platform thread model puts first (absent in the default mode). */
    static final String PLATFORM_THREADS_SOURCE = "fleetrelayPlatformThreads";

    /** Bean name of the platform-mode Tomcat pool (absent in the default mode). */
    static final String PLATFORM_TOMCAT_THREADS_BEAN = "platformTomcatThreads";

    /** Starts Tomcat on {@code wiring.listen()} and returns once it accepts connections. */
    public static Running start(Wiring wiring) {
        return start(wiring, StoreThreads.mode());
    }

    /**
     * Starts Tomcat with an explicit thread model. Default ({@link ThreadModel#VIRTUAL}): the application exactly as
     * before, with Boot's virtual-thread Tomcat executor from {@code spring.threads.virtual.enabled=true}. Platform:
     * one more initializer puts {@code spring.threads.virtual.enabled=false} first and registers
     * {@link PlatformTomcatThreads}, which gives Tomcat an external pool of platform threads.
     */
    static Running start(Wiring wiring, ThreadModel mode) {
        return start(wiring, mode, null);
    }

    /** {@code commandSource} replaces the store's {@code getCommand} in a test that counts reads; null in the service. */
    static Running start(Wiring wiring, ThreadModel mode, CommandReader commandSource) {
        SpringApplication app = new SpringApplication(ControlApiApplication.class);
        app.setRegisterShutdownHook(false);
        app.setBannerMode(Banner.Mode.OFF);
        app.setLogStartupInfo(false);
        app.addInitializers(ctx -> ctx.getBeanFactory().registerSingleton("wiring", wiring));
        if (commandSource != null) {
            app.addInitializers(ctx -> ctx.getBeanFactory().registerSingleton("commandSource", commandSource));
        }
        if (wiring.store() instanceof PostgresStore && Boolean.getBoolean(TerminalCommandCache.ENABLE_PROPERTY)) {
            app.addInitializers(ctx -> ((GenericApplicationContext) ctx).registerBean(
                    TerminalCommandCache.MANAGER_BEAN, CaffeineCacheManager.class,
                    () -> TerminalCommandCache.manager(System.getProperty(TerminalCommandCache.SIZE_PROPERTY))));
        }
        if (!mode.isVirtual()) {
            app.addInitializers(ControlApiApplication::platformThreads);
        }
        ConfigurableApplicationContext context = app.run();
        int port = ((WebServerApplicationContext) context).getWebServer().getPort();
        return new Running(context, port);
    }

    /**
     * Platform mode only: Boot's virtual-thread Tomcat customizer is switched off by a first property source, and the
     * pool is registered with {@code shutdown} as its destroy method.
     */
    static void platformThreads(ConfigurableApplicationContext context) {
        context.getEnvironment().getPropertySources().addFirst(new MapPropertySource(PLATFORM_THREADS_SOURCE,
                Map.of("spring.threads.virtual.enabled", "false")));
        ((GenericApplicationContext) context).registerBean(PLATFORM_TOMCAT_THREADS_BEAN, PlatformTomcatThreads.class,
                PlatformTomcatThreads::new, definition -> definition.setDestroyMethodName("shutdown"));
    }

    /**
     * Platform mode only: the Tomcat request pool ({@value StoreThreads#CONTROL_API_TOMCAT_THREADS} prestarted daemon
     * platform threads {@code http-pt-N}, unbounded queue) and the protocol-handler customizer that sets it as
     * Tomcat's external executor. Because the executor is external, Tomcat's {@code stop()} neither shuts it down,
     * waits for it nor interrupts its threads, as with the default mode's virtual executor. The bean's type is not
     * {@code Executor}. {@link #shutdown()} (its destroy method, after the web server has stopped) neither interrupts
     * nor waits.
     */
    static final class PlatformTomcatThreads implements TomcatProtocolHandlerCustomizer<ProtocolHandler> {
        private final ThreadPoolExecutor pool;

        PlatformTomcatThreads() {
            int size = StoreThreads.CONTROL_API_TOMCAT_THREADS;
            pool = new ThreadPoolExecutor(size, size, 0L, TimeUnit.MILLISECONDS, new LinkedBlockingQueue<>(),
                    Thread.ofPlatform().daemon().name("http-pt-", 0).factory());
            pool.prestartAllCoreThreads();
        }

        @Override
        public void customize(ProtocolHandler handler) {
            handler.setExecutor(pool);
        }

        ThreadPoolExecutor pool() {
            return pool;
        }

        void shutdown() {
            pool.shutdown();
        }
    }

    @Bean
    JsonMapper jsonMapper() {
        return GoJson.mapper();
    }

    @Bean
    ControlRouter controlRouter(Wiring wiring, ObjectProvider<CommandReader> sources,
            @Qualifier(TerminalCommandCache.MANAGER_BEAN) ObjectProvider<CaffeineCacheManager> managers) {
        CommandReader source = sources.getIfAvailable(() -> wiring.store()::getCommand);
        CaffeineCacheManager manager = managers.getIfAvailable();
        return new ControlRouter(wiring, manager == null ? source : new TerminalCommandCache(source, manager));
    }

    // Routes and Advice are member classes of this configuration, so Spring registers them itself.

    @Bean
    FilterRegistrationBean<ControlFilter> controlFilter() {
        FilterRegistrationBean<ControlFilter> bean = new FilterRegistrationBean<>(new ControlFilter(ControlHttp.mux()));
        bean.setOrder(Ordered.HIGHEST_PRECEDENCE);
        bean.addUrlPatterns("/*");
        bean.setDispatcherTypes(DispatcherType.REQUEST);
        return bean;
    }

    /**
     * Address and port from {@code HTTP_ADDR}, TRACE delivered to the mux, and the connector values Go's
     * {@code ListenAndServe} implies (AM7): no {@code Keep-Alive} response field, no read or idle timeout, no
     * connection cap, no header-count limit, the request-target characters and percent-escapes Go
     * accepts, and the {@code 100 Continue} sent on the first body read.
     */
    @Bean
    @Order(Ordered.LOWEST_PRECEDENCE)
    WebServerFactoryCustomizer<TomcatServletWebServerFactory> listenCustomizer(Wiring wiring) {
        return factory -> {
            ListenAddress listen = wiring.listen();
            factory.setAddress(address(listen));
            factory.setPort(listen.port());
            factory.addConnectorCustomizers(connector -> {
                connector.setAllowTrace(true);
                // Go routes %2F, %5C and a raw backslash like any other path byte; Tomcat rejects them by default.
                // GoMux decides on the raw request URI, so passing them through changes nothing else.
                connector.setEncodedSolidusHandling("passthrough");
                connector.setEncodedReverseSolidusHandling("passthrough");
                connector.setAllowBackslash(true);
                // Go routes a percent-escape that is not UTF-8 (/v1/commands/%FF is a lookup of "\xff"); Tomcat's
                // UTF-8 URI decoding answers 400 for it. ISO-8859-1 decodes every byte; nothing routes on the
                // decoded URI (GoMux and pathId use the raw request URI).
                connector.setURIEncoding("ISO-8859-1");
                ProtocolHandler handler = connector.getProtocolHandler();
                if (handler instanceof AbstractHttp11Protocol<?> http11) {
                    http11.setUseKeepAliveResponseHeader(false);
                    http11.setConnectionTimeout(-1);
                    http11.setKeepAliveTimeout(-1);
                    http11.setMaxConnections(-1);
                    // Go limits only the total header bytes, not the number of header fields (R0-7).
                    http11.setMaxHeaderCount(-1);
                    // Characters Go's parser accepts raw in a request target and Tomcat rejects by default (R0-6).
                    http11.setRelaxedPathChars(RELAXED_CHARS);
                    http11.setRelaxedQueryChars(RELAXED_CHARS);
                    http11.setContinueResponseTiming("onRead");
                    // maxTrailerSize stays Tomcat's 8192 (AM14 b, D-27): the buffer is allocated in every processor.
                    // Go's chunkedReader rejects a chunk-size line of 4095 bytes or more without its CRLF (4096-byte
                    // bufio buffer); Tomcat allows 8 KiB of extension. The extension limit makes a 2-hex-digit
                    // chunk-size line end where Go's does (D-10).
                    http11.setMaxExtensionSize(MAX_EXTENSION_SIZE);
                }
            });
        };
    }

    static InetAddress address(ListenAddress listen) {
        if (listen.host().isEmpty()) {
            return null;
        }
        String literal = listen.zone().isEmpty() ? listen.host() : listen.host() + "%" + listen.zone();
        try {
            return InetAddress.getByName(literal);
        } catch (UnknownHostException e) {
            throw new IllegalArgumentException("listen tcp " + listen.goListenForm() + ": " + e.getMessage(), e);
        }
    }

    /** Every request reaches one handler; the router re-runs the mux decision and switches on the pattern. */
    @Controller
    static final class Routes {
        private final ControlRouter router;

        Routes(ControlRouter router) {
            this.router = router;
        }

        @RequestMapping("/**")
        void handle(HttpServletRequest request, HttpServletResponse response) throws IOException {
            router.handle(request, response);
        }
    }

    /** Backstop: an exception that escapes a handler is 500 {@code internal error}, never a Spring error body. */
    @ControllerAdvice
    static final class Advice {
        @ExceptionHandler(Exception.class)
        void handle(Exception error, HttpServletResponse response) throws IOException {
            if (error instanceof ClientAbortException || response.isCommitted()) {
                return;
            }
            ControlRouter.writeErr(response, new IllegalStateException(error));
        }
    }
}
