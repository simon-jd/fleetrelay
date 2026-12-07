package dev.fleetrelay.benchmarks;

import dev.fleetrelay.runtime.GoMux;
import dev.fleetrelay.runtime.GoMuxFilter;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.concurrent.TimeUnit;
import org.openjdk.jmh.annotations.Benchmark;
import org.openjdk.jmh.annotations.BenchmarkMode;
import org.openjdk.jmh.annotations.Fork;
import org.openjdk.jmh.annotations.Level;
import org.openjdk.jmh.annotations.Measurement;
import org.openjdk.jmh.annotations.Mode;
import org.openjdk.jmh.annotations.OutputTimeUnit;
import org.openjdk.jmh.annotations.Param;
import org.openjdk.jmh.annotations.Scope;
import org.openjdk.jmh.annotations.Setup;
import org.openjdk.jmh.annotations.State;
import org.openjdk.jmh.annotations.Threads;
import org.openjdk.jmh.annotations.Warmup;

/**
 * {@link GoMuxFilter#doFilter} per request, on the production filter with every statement it runs today (including
 * the request counter and the observed-target write that P5-5 removes), in front of a stub chain. One filter
 * instance is shared by all benchmark threads, as the container shares it: {@code filter} runs one thread,
 * {@code filterShared4} four threads on the same instance, so the shared writes contend.
 *
 * <p>The mux holds the stream gateway's routes (stream-gateway GatewayHttpConfig.java:37-43); only the public
 * constructor and {@code doFilter} are called, which exist before and after P5-5. Requests: {@code match}
 * ({@code GET /readyz}), {@code query} ({@code GET /readyz?verbose=1}, the path that also builds the target string
 * with its query) and {@code miss} ({@code GET /missing}, the filter's own 404 reply, chain not called).
 *
 * <p>Setup checks, once per trial and thread, the reply each request gets from a separate filter: status, body,
 * content type and whether the chain ran.
 */
@BenchmarkMode(Mode.AverageTime)
@OutputTimeUnit(TimeUnit.NANOSECONDS)
@Warmup(iterations = 5, time = 1)
@Measurement(iterations = 5, time = 1)
@Fork(3)
public class GoMuxFilterBench {

    static GoMux gatewayMux() {
        return GoMux.builder()
                .handle("GET /healthz")
                .handle("GET /readyz")
                .handle("GET /metrics")
                .handle("GET /ws")
                .build();
    }

    @State(Scope.Benchmark)
    public static class Shared {
        GoMuxFilter filter;

        @Setup(Level.Trial)
        public void build() {
            filter = new GoMuxFilter(gatewayMux());
        }
    }

    @State(Scope.Thread)
    public static class Exchange {

        @Param({"match", "query", "miss"})
        public String request;

        ServletStubs.Request req;
        final ServletStubs.Response res = new ServletStubs.Response();
        final ServletStubs.Chain chain = new ServletStubs.Chain();

        @Setup(Level.Trial)
        public void build() throws Exception {
            req = switch (request) {
                case "match" -> new ServletStubs.Request("GET", "/readyz", null);
                case "query" -> new ServletStubs.Request("GET", "/readyz", "verbose=1");
                case "miss" -> new ServletStubs.Request("GET", "/missing", null);
                default -> throw new IllegalStateException("unknown request " + request);
            };
            GoMuxFilter check = new GoMuxFilter(gatewayMux());
            res.clearForNextRequest();
            check.doFilter(req, res, chain);
            if (request.equals("miss")) {
                Sanity.check(chain.calls == 0, "miss: the chain ran");
                Sanity.check(res.getStatus() == 404, "miss: status " + res.getStatus());
                Sanity.check(Arrays.equals(res.body(), "404 page not found\n".getBytes(StandardCharsets.UTF_8)),
                        "miss: body");
                Sanity.check("nosniff".equals(res.getHeader("X-Content-Type-Options")), "miss: nosniff header");
            } else {
                Sanity.check(chain.calls == 1, request + ": the chain ran " + chain.calls + " times");
                Sanity.check(res.getStatus() == 200, request + ": status " + res.getStatus());
                Sanity.check(Arrays.equals(res.body(), ServletStubs.Chain.BODY), request + ": body");
            }
            Sanity.check("text/plain; charset=utf-8".equals(res.getContentType()),
                    request + ": content type " + res.getContentType());
            res.clearForNextRequest();
        }
    }

    private static int once(Shared shared, Exchange ex) throws Exception {
        ex.res.clearForNextRequest();
        shared.filter.doFilter(ex.req, ex.res, ex.chain);
        return ex.res.getStatus() + ex.res.bodyLength();
    }

    @Benchmark
    @Threads(1)
    public int filter(Shared shared, Exchange ex) throws Exception {
        return once(shared, ex);
    }

    @Benchmark
    @Threads(4)
    public int filterShared4(Shared shared, Exchange ex) throws Exception {
        return once(shared, ex);
    }
}
