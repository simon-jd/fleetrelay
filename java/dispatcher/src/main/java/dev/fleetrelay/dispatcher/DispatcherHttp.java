package dev.fleetrelay.dispatcher;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.GoHttp;
import dev.fleetrelay.runtime.GoMux;
import dev.fleetrelay.runtime.GoMuxFilter;
import dev.fleetrelay.store.OutboxStats;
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
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.locks.LockSupport;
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
    private static final Path TCP = Path.of("/proc/net/tcp");
    private static final Path TCP6 = Path.of("/proc/net/tcp6");
    private static final char[] HEX = "0123456789ABCDEF".toCharArray();

    private final DispatchStore store;
    private final RedisOps redis;

    DispatcherHttp(DispatchStore store, RedisOps redis) {
        this.store = store;
        this.redis = redis;
    }

    static Server start(ListenAddress address, DispatchStore store, RedisOps redis) {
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
        ExecutorService executor = Executors.newVirtualThreadPerTaskExecutor();
        factory.addConnectorCustomizers(connector -> {
            if (connector.getProtocolHandler() instanceof AbstractProtocol<?> protocol) {
                protocol.setExecutor(executor);
            }
        });
        GoMux mux = GoMux.builder()
                .handle("GET /healthz")
                .handle("GET /readyz")
                .handle("GET /metrics")
                .build();
        DispatcherHttp servlet = new DispatcherHttp(store, redis);
        WebServer web = factory.getWebServer(context -> {
            var filter = context.addFilter("gomux", new GoMuxFilter(mux));
            filter.setAsyncSupported(true);
            filter.addMappingForUrlPatterns(EnumSet.of(DispatcherType.REQUEST), false, "/*");
            var registration = context.addServlet("dispatcher", servlet);
            registration.setAsyncSupported(true);
            registration.setLoadOnStartup(1);
            registration.addMapping("/");
        });
        web.start();
        return new Server(web, executor);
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
        Thread.ofVirtual().name("readyz").start(() -> {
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
        Thread.ofVirtual().name("metrics").start(() -> {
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

    /**
     * Polls the kernel TCP table until the peer leaves ESTABLISHED. Tomcat's poller is not registered for read after a
     * body-less GET, so this is the signal that cancels the in-flight call.
     */
    private static final class CloseWatch {
        private final AtomicBoolean stop;
        private final Thread thread;

        private CloseWatch(AtomicBoolean stop, Thread thread) {
            this.stop = stop;
            this.thread = thread;
        }

        private static CloseWatch start(HttpServletRequest request, Ctx ctx) {
            List<TcpKey> keys = keys(request);
            AtomicBoolean stop = new AtomicBoolean();
            Thread thread = Thread.ofVirtual().name("req-close").unstarted(() -> {
                while (!stop.get()) {
                    if (peerClosed(keys)) {
                        ctx.cancel();
                        return;
                    }
                    LockSupport.parkNanos(10_000_000L);
                }
            });
            CloseWatch watch = new CloseWatch(stop, thread);
            thread.start();
            return watch;
        }

        private void stop() {
            stop.set(true);
            thread.interrupt();
            try {
                thread.join(Duration.ofMillis(200));
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private record TcpKey(boolean v6, String local, String remote) {}

    private static List<TcpKey> keys(HttpServletRequest request) {
        try {
            byte[] local = InetAddress.getByName(request.getLocalAddr()).getAddress();
            byte[] remote = InetAddress.getByName(request.getRemoteAddr()).getAddress();
            String localPort = port(request.getLocalPort());
            String remotePort = port(request.getRemotePort());
            List<TcpKey> keys = new ArrayList<>(2);
            keys.add(new TcpKey(local.length != 4, procAddress(local) + ":" + localPort,
                    procAddress(remote) + ":" + remotePort));
            if (local.length == 4 && remote.length == 4) {
                keys.add(new TcpKey(true, procAddress(v4Mapped(local)) + ":" + localPort,
                        procAddress(v4Mapped(remote)) + ":" + remotePort));
            }
            return keys;
        } catch (IOException e) {
            return List.of();
        }
    }

    private static String port(int port) {
        char[] hex = new char[4];
        hex[0] = HEX[(port >>> 12) & 0xf];
        hex[1] = HEX[(port >>> 8) & 0xf];
        hex[2] = HEX[(port >>> 4) & 0xf];
        hex[3] = HEX[port & 0xf];
        return new String(hex);
    }

    /** Kernel {@code /proc/net} address: each 32-bit word is little-endian. */
    private static String procAddress(byte[] networkOrder) {
        char[] hex = new char[networkOrder.length * 2];
        int out = 0;
        for (int word = 0; word < networkOrder.length; word += 4) {
            for (int i = 3; i >= 0; i--) {
                int b = networkOrder[word + i] & 0xff;
                hex[out++] = HEX[b >>> 4];
                hex[out++] = HEX[b & 0xf];
            }
        }
        return new String(hex);
    }

    private static byte[] v4Mapped(byte[] v4) {
        byte[] mapped = new byte[16];
        mapped[10] = (byte) 0xff;
        mapped[11] = (byte) 0xff;
        mapped[12] = v4[0];
        mapped[13] = v4[1];
        mapped[14] = v4[2];
        mapped[15] = v4[3];
        return mapped;
    }

    private static boolean peerClosed(List<TcpKey> keys) {
        if (keys.isEmpty()) {
            return false;
        }
        String tcp = readTable(TCP);
        String tcp6 = readTable(TCP6);
        for (TcpKey key : keys) {
            String state = findState(key.v6 ? tcp6 : tcp, key.local, key.remote);
            if (state != null && !"01".equals(state)) {
                return true;
            }
        }
        return false;
    }

    private static String readTable(Path path) {
        try {
            return Files.readString(path);
        } catch (IOException e) {
            return "";
        }
    }

    private static String findState(String table, String local, String remote) {
        int start = 0;
        int length = table.length();
        while (start < length) {
            int end = table.indexOf('\n', start);
            if (end < 0) {
                end = length;
            }
            String state = stateOf(table, start, end, local, remote);
            if (state != null) {
                return state;
            }
            start = end + 1;
        }
        return null;
    }

    private static String stateOf(String table, int start, int end, String local, String remote) {
        int localAt = indexOfToken(table, start, end, local);
        if (localAt < 0) {
            return null;
        }
        int remoteAt = indexOfToken(table, localAt + local.length(), end, remote);
        if (remoteAt < 0) {
            return null;
        }
        int stateAt = skipSpace(table, remoteAt + remote.length(), end);
        int stateEnd = stateAt;
        while (stateEnd < end && table.charAt(stateEnd) > ' ') {
            stateEnd++;
        }
        if (stateEnd == stateAt) {
            return null;
        }
        return table.substring(stateAt, stateEnd);
    }

    private static int indexOfToken(String table, int start, int end, String token) {
        int at = table.indexOf(token, start);
        if (at < 0 || at + token.length() > end) {
            return -1;
        }
        return at;
    }

    private static int skipSpace(String table, int at, int end) {
        while (at < end && table.charAt(at) <= ' ') {
            at++;
        }
        return at;
    }

    static final class Server {
        private final WebServer web;
        private final ExecutorService executor;

        private Server(WebServer web, ExecutorService executor) {
            this.web = web;
            this.executor = executor;
        }

        int port() {
            return web.getPort();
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
                executor.close();
            }
        }
    }
}
