package dev.fleetrelay.dispatcher;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.runtime.CloseWatch;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.GoHttp;
import dev.fleetrelay.runtime.GoMux;
import dev.fleetrelay.runtime.GoMuxFilter;
import dev.fleetrelay.runtime.GoServerRules;
import dev.fleetrelay.runtime.GoTomcatDefaults;
import dev.fleetrelay.store.OutboxStats;
import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import jakarta.servlet.AsyncContext;
import jakarta.servlet.AsyncEvent;
import jakarta.servlet.AsyncListener;
import jakarta.servlet.DispatcherType;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServlet;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.net.InetAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.EnumSet;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import org.apache.catalina.connector.Request;
import org.apache.catalina.connector.Response;
import org.apache.catalina.valves.ValveBase;
import org.apache.coyote.AbstractProtocol;
import org.springframework.boot.tomcat.servlet.TomcatServletWebServerFactory;
import org.springframework.boot.web.server.WebServer;

/** {@code /healthz}, {@code /readyz} and {@code /metrics} behind {@link GoMuxFilter}. */
public final class DispatcherHttp extends HttpServlet {

    private static final byte[] OK = "{\"status\":\"ok\"}".getBytes(StandardCharsets.UTF_8);
    private static final String REQUEST_ASYNC = "dev.fleetrelay.dispatcher.async";
    private static final String CHAIN_DONE = "dev.fleetrelay.dispatcher.chain";
    private static final String REQUEST_WATCH = "dev.fleetrelay.dispatcher.watch";

    private final DispatchStore store;
    private final RedisOps redis;
    /** Platform mode: the pool that runs the /readyz and /metrics workers; {@code null} in the default mode. */
    private final ExecutorService probes;

    DispatcherHttp(DispatchStore store, RedisOps redis) {
        this(store, redis, null);
    }

    DispatcherHttp(DispatchStore store, RedisOps redis, ExecutorService probes) {
        this.store = store;
        this.redis = redis;
        this.probes = probes;
    }

    static Server start(ListenAddress address, DispatchStore store, RedisOps redis) {
        return start(address, store, redis, StoreThreads.mode());
    }

    /**
     * Default mode: Tomcat's external executor is a virtual thread per task and each /readyz or /metrics worker is a
     * new virtual thread, as before. Platform mode ({@code fleetrelay.threads=platform}): Tomcat's executor is a fixed
     * pool of {@value StoreThreads#DISPATCHER_HTTP_THREADS} daemon threads ({@code dispatcher-http-N}) and the workers
     * run on a separate fixed pool of {@value StoreThreads#DISPATCHER_PROBE_THREADS} ({@code dispatcher-probe-N});
     * both queue when busy and start all their threads here.
     */
    static Server start(ListenAddress address, DispatchStore store, RedisOps redis, ThreadModel mode) {
        TomcatServletWebServerFactory factory = new TomcatServletWebServerFactory();
        factory.setPort(address.port());
        if (!address.host().isEmpty()) {
            try {
                factory.setAddress(InetAddress.getByName(address.host()));
            } catch (IOException e) {
                throw new IllegalStateException(e);
            }
        }
        factory.setRegisterDefaultServlet(false);
        factory.addContextValves(new ChainGate());
        factory.addContextCustomizers(GoTomcatDefaults::quietErrorPage);
        ExecutorService executor = mode.isVirtual()
                ? Executors.newVirtualThreadPerTaskExecutor()
                : fixedPool(StoreThreads.DISPATCHER_HTTP_THREADS, "dispatcher-http-");
        ExecutorService probes = mode.isVirtual()
                ? null
                : fixedPool(StoreThreads.DISPATCHER_PROBE_THREADS, "dispatcher-probe-");
        factory.addConnectorCustomizers(connector -> {
            if (connector.getProtocolHandler() instanceof AbstractProtocol<?> protocol) {
                protocol.setExecutor(executor);
            }
            GoTomcatDefaults.customize(connector);
        });
        GoMux mux = GoMux.builder()
                .handle("GET /healthz")
                .handle("GET /readyz")
                .handle("GET /metrics")
                .build();
        DispatcherHttp servlet = new DispatcherHttp(store, redis, probes);
        WebServer web = factory.getWebServer(context -> {
            GoServerRules.install(context);
            var filter = context.addFilter("gomux", new GoMuxFilter(mux, GoTomcatDefaults.keepHeadLength()));
            filter.setAsyncSupported(true);
            filter.addMappingForUrlPatterns(EnumSet.of(DispatcherType.REQUEST), false, "/*");
            var registration = context.addServlet("dispatcher", servlet);
            registration.setAsyncSupported(true);
            registration.setLoadOnStartup(1);
            registration.addMapping("/");
        });
        web.start();
        return new Server(web, executor, probes);
    }

    /** Platform mode: a fixed pool of prestarted daemon threads named {@code <prefix>N} with an unbounded queue. */
    static ThreadPoolExecutor fixedPool(int size, String prefix) {
        ThreadFactory factory = Thread.ofPlatform().daemon().name(prefix, 0).factory();
        ThreadPoolExecutor pool = new ThreadPoolExecutor(size, size, 0L, TimeUnit.MILLISECONDS,
                new LinkedBlockingQueue<>(), factory);
        pool.prestartAllCoreThreads();
        return pool;
    }

    /** Runs a /readyz or /metrics worker: a new virtual thread named {@code name}, or the probe pool in platform mode. */
    void worker(String name, Runnable body) {
        if (probes == null) {
            Thread.ofVirtual().name(name).start(body);
        } else {
            probes.execute(body);
        }
    }

    @Override
    protected void service(HttpServletRequest request, HttpServletResponse response) throws IOException {
        switch (request.getRequestURI()) {
            case "/healthz" -> writeOk(response);
            case "/readyz" -> ready(request, response);
            case "/metrics" -> metrics(request, response);
            default -> GoHttp.error(response, "404 page not found", 404);
        }
    }

    private void ready(HttpServletRequest request, HttpServletResponse response) {
        Ctx ctx = openRequest(request);
        CountDownLatch chain = armChain(request);
        worker("readyz", () -> {
            boolean ok = false;
            try {
                ctx.call(() -> {
                    store.ping();
                    redis.ping();
                    return null;
                });
                ok = true;
            } catch (Exception ignored) {
                // A failed or cancelled ping is 503.
            } finally {
                stopWatch(request);
            }
            awaitChain(chain);
            try {
                if (ok) {
                    writeOk(response);
                } else {
                    GoHttp.error(response, "unavailable", 503);
                }
                response.flushBuffer();
            } catch (IOException | IllegalStateException ignored) {
                // The client closed the socket before the status was written.
            } finally {
                closeRequest(request, ctx);
            }
        });
    }

    private void metrics(HttpServletRequest request, HttpServletResponse response) {
        Ctx requestCtx = openRequest(request);
        CountDownLatch chain = armChain(request);
        worker("metrics", () -> {
            Ctx ctx = requestCtx.withTimeout(Duration.ofSeconds(1));
            OutboxStats stats = null;
            try {
                stats = ctx.call(store::outboxStats);
            } catch (Exception ignored) {
                // A failed or cancelled scrape is 503. The 1s budget stays a child of the request context.
            } finally {
                ctx.cancel();
                stopWatch(request);
            }
            awaitChain(chain);
            try {
                if (stats != null) {
                    byte[] body = MetricsText.exposition(stats).getBytes(StandardCharsets.UTF_8);
                    response.setStatus(200);
                    response.setContentType(MetricsText.CONTENT_TYPE);
                    response.getOutputStream().write(body);
                } else {
                    GoHttp.error(response, "outbox metrics unavailable", 503);
                }
                response.flushBuffer();
            } catch (IOException | IllegalStateException ignored) {
                // The client closed the socket before the body was written.
            } finally {
                closeRequest(request, requestCtx);
            }
        });
    }

    /**
     * A cancellable context for this request. The servlet returns while {@link Ctx#call} is still running. A finished
     * GET is not registered for read, so the poller does not observe a later client FIN. The watch below reads the
     * kernel TCP state and cancels this context while the call is in progress. The metrics timeout is a child.
     */
    private static Ctx openRequest(HttpServletRequest request) {
        Ctx ctx = Ctx.background().withCancel();
        AsyncContext async = request.startAsync();
        async.setTimeout(0);
        async.addListener(new AsyncListener() {
            @Override
            public void onComplete(AsyncEvent event) {
                ctx.cancel();
            }

            @Override
            public void onTimeout(AsyncEvent event) {
                ctx.cancel();
            }

            @Override
            public void onError(AsyncEvent event) {
                ctx.cancel();
            }

            @Override
            public void onStartAsync(AsyncEvent event) {}
        });
        request.setAttribute(REQUEST_ASYNC, async);
        request.setAttribute(REQUEST_WATCH, CloseWatch.start(request, ctx));
        return ctx;
    }

    private static void stopWatch(HttpServletRequest request) {
        Object watch = request.getAttribute(REQUEST_WATCH);
        if (watch instanceof CloseWatch started) {
            started.stop();
        }
    }

    private static CountDownLatch armChain(HttpServletRequest request) {
        CountDownLatch chain = new CountDownLatch(1);
        request.setAttribute(CHAIN_DONE, chain);
        return chain;
    }

    /** Waits until the context valve has returned through the filter, so the body is written after {@code finish}. */
    private static void awaitChain(CountDownLatch chain) {
        try {
            if (!chain.await(5, TimeUnit.SECONDS)) {
                throw new IllegalStateException("dispatcher chain did not return");
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private static void closeRequest(HttpServletRequest request, Ctx ctx) {
        ctx.cancel();
        Object async = request.getAttribute(REQUEST_ASYNC);
        if (async instanceof AsyncContext started) {
            try {
                started.complete();
            } catch (IllegalStateException ignored) {
                // The container already completed this context.
            }
        }
    }

    private static void writeOk(HttpServletResponse response) throws IOException {
        response.setStatus(200);
        response.getOutputStream().write(OK);
    }

    /**
     * Runs outside the servlet. After {@link #getNext()} returns, the filter has finished and the container thread
     * can observe a client close while the handler call is still running.
     */
    private static final class ChainGate extends ValveBase {
        private ChainGate() {
            setAsyncSupported(true);
        }

        @Override
        public void invoke(Request request, Response response) throws IOException, ServletException {
            getNext().invoke(request, response);
            Object gate = request.getAttribute(CHAIN_DONE);
            if (gate instanceof CountDownLatch latch) {
                latch.countDown();
            }
        }
    }

    static final class Server {
        private final WebServer web;
        private final ExecutorService executor;
        private final ExecutorService probes;

        private Server(WebServer web, ExecutorService executor, ExecutorService probes) {
            this.web = web;
            this.executor = executor;
            this.probes = probes;
        }

        int port() {
            return web.getPort();
        }

        /** Tomcat's external executor (test visibility). */
        ExecutorService executor() {
            return executor;
        }

        /** The /readyz and /metrics worker pool in platform mode, {@code null} in the default mode (test visibility). */
        ExecutorService probes() {
            return probes;
        }

        void shutdown() {
            Ctx ctx = Ctx.background().withTimeout(Duration.ofSeconds(3));
            try {
                ctx.call(() -> {
                    // stop() drops the connectors. destroy() runs Tomcat's server stop, which releases the
                    // non-daemon await thread Spring starts so the process can exit.
                    web.stop();
                    web.destroy();
                    return null;
                });
            } catch (Exception ignored) {
                // Go's Shutdown returns when the budget elapses. The process still exits.
            } finally {
                ctx.cancel();
                if (probes != null) {
                    // Platform mode: no wait and no interrupt, as the default mode's unawaited virtual workers.
                    probes.shutdown();
                }
                executor.close();
            }
        }
    }
}
