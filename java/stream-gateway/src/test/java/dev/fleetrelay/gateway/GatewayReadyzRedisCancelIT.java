package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.gateway.connect.ControlClient;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.testsupport.RedisFixture;
import jakarta.servlet.ServletOutputStream;
import jakarta.servlet.WriteListener;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.reflect.Proxy;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * The Redis half of {@code /readyz}'s request binding (cmd/stream-gateway/main.go:482-493): a PING that Redis does
 * not answer ends as soon as the request does, well before the shared connection's 3 s command timeout, and the
 * connection still answers afterwards. Only this test's own Redis connection is stalled, by a proxy that holds the
 * bytes the gateway sends, so the shared test Redis is not paused for anyone else.
 */
@Timeout(60)
class GatewayReadyzRedisCancelIT {

    /** Well under the 3 s command timeout a PING that ignores its context would wait for. */
    private static final Duration PROMPT = Duration.ofMillis(1500);

    @Test
    void cancellingTheContextEndsAStalledPing() throws Exception {
        try (RedisFixture fixture = RedisFixture.open(); StallProxy proxy = new StallProxy(fixture.address)) {
            GatewayRedis redis = new GatewayRedis();
            redis.start("127.0.0.1:" + proxy.port());
            try {
                assertTrue(redis.ping(Ctx.background()), "PING before the stall");
                proxy.stall();
                Ctx ctx = Ctx.background().withCancel();
                CompletableFuture<Boolean> result = new CompletableFuture<>();
                Thread.ofVirtual().start(() -> result.complete(redis.ping(ctx)));
                Thread.sleep(300);
                assertFalse(result.isDone(), "the stalled PING is still waiting for Redis");
                long cancelled = System.nanoTime();
                ctx.cancel();
                assertEquals(false, result.get(PROMPT.toMillis(), TimeUnit.MILLISECONDS));
                assertTrue(System.nanoTime() - cancelled < PROMPT.toNanos());
                proxy.release();
                assertTrue(redis.ping(Ctx.background()), "the shared connection answers after the stall");
            } finally {
                proxy.release();
                redis.close();
            }
        }
    }

    @Test
    void readyzEndsWhenTheClientLeavesDuringAStalledPing() throws Exception {
        try (RedisFixture fixture = RedisFixture.open(); StallProxy proxy = new StallProxy(fixture.address)) {
            GatewayRedis redis = new GatewayRedis();
            redis.start("127.0.0.1:" + proxy.port());
            GatewayServing serving = new GatewayServing();
            serving.start();
            // Never called: the PING fails first. Port 9 (discard) is not listened on.
            ControlClient control = new ControlClient("http://127.0.0.1:9", "", "");
            GatewayProbeServlet servlet = new GatewayProbeServlet(redis, control, serving);
            try (ServerSocket listen = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"));
                    Socket client = new Socket()) {
                client.connect(listen.getLocalSocketAddress(), 2000);
                try (Socket accepted = listen.accept()) {
                    // The request describes a real connection, so the close watch sees it leave ESTABLISHED.
                    HttpServletRequest request = request(accepted);
                    Response response = new Response();
                    proxy.stall();
                    CompletableFuture<Void> done = new CompletableFuture<>();
                    Thread.ofVirtual().start(() -> {
                        try {
                            servlet.doGet(request, response.proxy());
                            done.complete(null);
                        } catch (Throwable failure) {
                            done.completeExceptionally(failure);
                        }
                    });
                    Thread.sleep(300);
                    assertFalse(done.isDone(), "readyz is still waiting for the stalled PING");
                    long left = System.nanoTime();
                    client.close();
                    done.get(PROMPT.toMillis(), TimeUnit.MILLISECONDS);
                    assertTrue(System.nanoTime() - left < PROMPT.toNanos());
                    assertEquals(503, response.status);
                    assertEquals("unavailable\n", response.body.toString(StandardCharsets.UTF_8));
                    proxy.release();
                    assertTrue(redis.ping(Ctx.background()), "the shared connection answers after the stall");
                }
            } finally {
                proxy.release();
                serving.stop();
                redis.close();
            }
        }
    }

    /** A GET of /readyz on {@code accepted}: the addresses and ports are the ones the close watch looks up. */
    private static HttpServletRequest request(Socket accepted) {
        return (HttpServletRequest) Proxy.newProxyInstance(GatewayReadyzRedisCancelIT.class.getClassLoader(),
                new Class<?>[] {HttpServletRequest.class}, (self, method, args) -> switch (method.getName()) {
                    case "getRequestURI" -> "/readyz";
                    case "getMethod" -> "GET";
                    case "getLocalAddr" -> accepted.getLocalAddress().getHostAddress();
                    case "getLocalPort" -> accepted.getLocalPort();
                    case "getRemoteAddr" -> accepted.getInetAddress().getHostAddress();
                    case "getRemotePort" -> accepted.getPort();
                    case "toString" -> "readyz request";
                    case "hashCode" -> System.identityHashCode(self);
                    case "equals" -> self == args[0];
                    default -> throw new UnsupportedOperationException(method.getName());
                });
    }

    /** Records what {@code GoHttp.error} and a success write. */
    private static final class Response {
        volatile int status = 200;
        final ByteArrayOutputStream body = new ByteArrayOutputStream();

        HttpServletResponse proxy() {
            ServletOutputStream out = new ServletOutputStream() {
                @Override
                public boolean isReady() {
                    return true;
                }

                @Override
                public void setWriteListener(WriteListener listener) {
                    throw new UnsupportedOperationException();
                }

                @Override
                public void write(int b) {
                    synchronized (body) {
                        body.write(b);
                    }
                }
            };
            return (HttpServletResponse) Proxy.newProxyInstance(GatewayReadyzRedisCancelIT.class.getClassLoader(),
                    new Class<?>[] {HttpServletResponse.class}, (self, method, args) -> switch (method.getName()) {
                        case "setStatus" -> {
                            status = (Integer) args[0];
                            yield null;
                        }
                        case "setHeader", "setContentType" -> null;
                        case "getOutputStream" -> out;
                        case "toString" -> "readyz response";
                        case "hashCode" -> System.identityHashCode(self);
                        case "equals" -> self == args[0];
                        default -> throw new UnsupportedOperationException(method.getName());
                    });
        }
    }

    /**
     * Forwards TCP to Redis. While stalled, bytes from the client wait at a gate instead of reaching Redis, so a
     * command sent then gets no reply until {@link #release}. Replies already on their way are not held.
     */
    private static final class StallProxy implements AutoCloseable {
        private final String host;
        private final int port;
        private final ServerSocket listen;
        private final List<Socket> sockets = new CopyOnWriteArrayList<>();
        private final Object gate = new Object();
        private boolean stalled;
        private volatile boolean closed;

        StallProxy(String address) throws IOException {
            int colon = address.lastIndexOf(':');
            host = address.substring(0, colon);
            port = Integer.parseInt(address.substring(colon + 1));
            listen = new ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"));
            Thread.ofVirtual().name("redis-stall").start(this::accept);
        }

        int port() {
            return listen.getLocalPort();
        }

        void stall() {
            synchronized (gate) {
                stalled = true;
            }
        }

        void release() {
            synchronized (gate) {
                stalled = false;
                gate.notifyAll();
            }
        }

        private void accept() {
            while (!closed) {
                Socket client;
                try {
                    client = listen.accept();
                } catch (IOException end) {
                    return;
                }
                Thread.ofVirtual().start(() -> bridge(client));
            }
        }

        private void bridge(Socket client) {
            sockets.add(client);
            Socket upstream = new Socket();
            sockets.add(upstream);
            try {
                upstream.connect(new InetSocketAddress(host, port), 2000);
                Thread.ofVirtual().start(() -> copy(upstream, client, false));
                copy(client, upstream, true);
            } catch (IOException ignored) {
                closeQuiet(client);
                closeQuiet(upstream);
            }
        }

        private void copy(Socket from, Socket to, boolean gated) {
            byte[] buffer = new byte[8192];
            try {
                InputStream in = from.getInputStream();
                OutputStream out = to.getOutputStream();
                int n;
                while ((n = in.read(buffer)) >= 0) {
                    if (gated) {
                        synchronized (gate) {
                            while (stalled && !closed) {
                                gate.wait();
                            }
                        }
                    }
                    out.write(buffer, 0, n);
                    out.flush();
                }
            } catch (IOException | InterruptedException ignored) {
                // Either side closed.
            } finally {
                closeQuiet(from);
                closeQuiet(to);
            }
        }

        @Override
        public void close() {
            closed = true;
            release();
            closeQuiet(listen);
            for (Socket socket : sockets) {
                closeQuiet(socket);
            }
        }

        private static void closeQuiet(AutoCloseable closeable) {
            try {
                closeable.close();
            } catch (Exception ignored) {
                // Already closed.
            }
        }
    }
}
