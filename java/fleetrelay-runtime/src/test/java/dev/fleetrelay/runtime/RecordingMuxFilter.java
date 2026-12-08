package dev.fleetrelay.runtime;

import jakarta.servlet.Filter;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.ServletRequest;
import jakarta.servlet.ServletResponse;
import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Test-side observation of {@link GoMuxFilter}. Registered in the filter's place, it counts each request the
 * container hands it, records the target the filter routes on ({@link GoMuxFilter#muxPath} of the same request plus
 * the query string), and then passes the same request and response objects to the real filter.
 */
final class RecordingMuxFilter implements Filter {

    private final GoMuxFilter inner;
    private final AtomicLong entries = new AtomicLong();
    private volatile String observedTarget;

    RecordingMuxFilter(GoMuxFilter inner) {
        this.inner = inner;
    }

    /** Requests the container passed to the filter so far. */
    long entries() {
        return entries.get();
    }

    /** The target of the last request that entered: the routed path, plus {@code ?query} when there is a query. */
    String observedTarget() {
        return observedTarget;
    }

    @Override
    public void doFilter(ServletRequest request, ServletResponse response, FilterChain chain)
            throws IOException, ServletException {
        entries.incrementAndGet();
        HttpServletRequest http = (HttpServletRequest) request;
        String uri = GoMuxFilter.muxPath(http);
        String query = http.getQueryString();
        observedTarget = query == null || query.isEmpty() ? uri : uri + "?" + query;
        inner.doFilter(request, response, chain);
    }
}
