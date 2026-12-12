package dev.fleetrelay.gateway.connect;

import static java.util.concurrent.TimeUnit.SECONDS;
import static org.junit.jupiter.api.Assertions.*;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import dev.fleetrelay.runtime.Ctx;
import io.netty.util.concurrent.Future;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.Executors;
import java.util.function.Supplier;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

@Timeout(20)
class CallbackLeaseTest {
    private static final ControlClient.AckBody ACK =
            new ControlClient.AckBody("ok", "d", 3, "g", 7, "OK", 9);

    @Test
    void dispatchedCancellationCannotTouchTheNextLease() throws Exception {
        var captured = new CompletableFuture<Supplier<Future<?>>>();
        var returned = new CompletableFuture<Void>();
        var pool = new CallbackPool(action -> {
            // Stop A's actual context listener before it submits the close to the I/O loop.
            if (!captured.complete(action)) action.get();
        }, () -> returned.complete(null));
        try (var upstream = new Upstream(); var client = upstream.client(pool)) {
            var a = ack(client, "a");
            var first = upstream.first.get(2, SECONDS);
            upstream.prefix(first); // Complete 2xx head, positive length, only one byte of two.
            var lateCancel = captured.get(2, SECONDS);
            a.get(1, SECONDS);
            assertFalse(returned.isDone(), "lease returned with an incomplete body");
            upstream.suffix(first);
            returned.get(2, SECONDS); // The final body byte was decoded and the lease was released.

            var b = ack(client, "b");
            var second = upstream.second.get(2, SECONDS);
            assertEquals(first.getRemoteAddress(), second.getRemoteAddress());
            lateCancel.get().sync(); // The old action has run on the I/O loop while B owns the socket.
            upstream.noContent(second);
            b.get(2, SECONDS);
            assertEquals(List.of("/v1/commands/a/ack", "/v1/commands/b/ack"), upstream.posts);
        }
    }

    @Test
    void anInFlightCallbackDoesNotReserveCapacityNeededByAnotherCall() throws Exception {
        try (var upstream = new Upstream(); var client = upstream.client(new CallbackPool())) {
            var a = ack(client, "a");
            var first = upstream.first.get(2, SECONDS);
            var b = ack(client, "b");
            var second = upstream.second.get(1, SECONDS);
            assertNotEquals(first.getRemoteAddress(), second.getRemoteAddress());
            upstream.noContent(second);
            b.get(1, SECONDS);
            assertFalse(a.isDone());
            upstream.noContent(first);
            a.get(1, SECONDS);
            assertEquals(List.of("/v1/commands/a/ack", "/v1/commands/b/ack"), upstream.posts);
        }
    }

    private static CompletableFuture<Void> ack(ControlClient client, String id) {
        return CompletableFuture.runAsync(() -> client.ack(Ctx.background(), id, ACK),
                task -> Thread.ofVirtual().start(task));
    }

    /** Records every fully received POST, including unexpected replays on another physical connection. */
    private static final class Upstream implements AutoCloseable {
        final HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        final java.util.concurrent.ExecutorService workers = Executors.newVirtualThreadPerTaskExecutor();
        final List<String> posts = new CopyOnWriteArrayList<>();
        final CompletableFuture<HttpExchange> first = new CompletableFuture<>();
        final CompletableFuture<HttpExchange> second = new CompletableFuture<>();

        Upstream() throws IOException {
            server.setExecutor(workers);
            server.createContext("/", exchange -> {
                String path = exchange.getRequestURI().getRawPath();
                if (!"POST".equals(exchange.getRequestMethod()) || exchange.getRequestBody().readAllBytes().length == 0) {
                    exchange.close();
                    return;
                }
                posts.add(path);
                var receipt = path.equals("/v1/commands/a/ack") ? first : second;
                if (!receipt.complete(exchange)) noContent(exchange);
            });
            server.start();
        }

        ControlClient client(CallbackPool pool) {
            return new ControlClient("http://127.0.0.1:" + server.getAddress().getPort(), "internal", "operator", pool);
        }

        void prefix(HttpExchange exchange) throws IOException {
            exchange.sendResponseHeaders(200, 2);
            exchange.getResponseBody().write('x');
            exchange.getResponseBody().flush();
        }

        void suffix(HttpExchange exchange) throws IOException {
            try (exchange) {
                exchange.getResponseBody().write('y');
            }
        }

        void noContent(HttpExchange exchange) throws IOException {
            try (exchange) {
                exchange.sendResponseHeaders(204, -1);
            }
        }

        @Override
        public void close() {
            server.stop(0);
            workers.close();
        }
    }
}
