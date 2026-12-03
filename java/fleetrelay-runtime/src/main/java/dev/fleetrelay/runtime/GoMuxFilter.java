package dev.fleetrelay.runtime;

import jakarta.servlet.Filter;
import jakarta.servlet.FilterChain;
import jakarta.servlet.FilterConfig;
import jakarta.servlet.ServletException;
import jakarta.servlet.ServletRequest;
import jakarta.servlet.ServletResponse;
import jakarta.servlet.ServletResponseWrapper;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletRequestWrapper;
import jakarta.servlet.ServletOutputStream;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.servlet.http.HttpServletResponseWrapper;
import java.io.IOException;
import java.io.PrintWriter;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.Locale;
import java.util.concurrent.atomic.LongAdder;

/**
 * Applies {@link GoMux} in front of the servlet chain for {@code DispatcherType.REQUEST}.
 * The container mapping is {@code /*}. This filter adds no header. It uses {@code setStatus}, never {@code sendError}.
 * A non-match does not call the chain.
 */
public final class GoMuxFilter implements Filter {

    private final GoMux mux;
    private final boolean headContentLength;
    private final LongAdder entries = new LongAdder();
    volatile String observedTarget;

    public GoMuxFilter(GoMux mux) {
        this(mux, false);
    }

    /**
     * @param headContentLength when true, a HEAD reply carries the Content-Length of the body that was written and
     *     discarded. Go's server does this. The default leaves the length unset; control-api fills mux misses itself.
     */
    public GoMuxFilter(GoMux mux, boolean headContentLength) {
        this.mux = mux;
        this.headContentLength = headContentLength;
    }

    public long entries() {
        return entries.sum();
    }

    public void resetEntries() {
        entries.reset();
    }

    @Override
    public void init(FilterConfig filterConfig) {}

    @Override
    public void doFilter(ServletRequest request, ServletResponse response, FilterChain chain)
            throws IOException, ServletException {
        entries.increment();
        HttpServletRequest http = (HttpServletRequest) request;
        HttpServletResponse httpResponse = preserveContentType((HttpServletResponse) response);
        String uri = http.getRequestURI();
        String context = http.getContextPath();
        if (context != null && !context.isEmpty() && uri.startsWith(context)) {
            uri = uri.substring(context.length());
            if (uri.isEmpty()) {
                uri = "/";
            }
        }
        String query = http.getQueryString();
        observedTarget = query == null || query.isEmpty() ? uri : uri + "?" + query;
        GoMux.Decision decision = mux.decide(http.getMethod(), uri, query);
        if (decision.kind != GoMux.Kind.MATCH) {
            HttpServletResponse target = "HEAD".equals(http.getMethod())
                    ? (HttpServletResponse) GoHttp.sniffing(GoHttp.discardingBody(httpResponse, headContentLength))
                    : httpResponse;
            try {
                GoHttp.writeDecision(target, http.getMethod(), decision);
            } finally {
                GoHttp.finish(target);
            }
            return;
        }
        boolean headOnGet = "HEAD".equals(http.getMethod()) && decision.pattern.startsWith("GET ");
        HttpServletRequest downstream = http;
        HttpServletResponse upstream;
        if (headOnGet) {
            downstream = new HttpServletRequestWrapper(http) {
                @Override
                public String getMethod() {
                    return "GET";
                }
            };
            upstream = (HttpServletResponse) GoHttp.sniffing(GoHttp.discardingBody(httpResponse, headContentLength));
        } else {
            upstream = (HttpServletResponse) GoHttp.sniffing(httpResponse);
        }
        try {
            chain.doFilter(downstream, upstream);
        } finally {
            GoHttp.finish(upstream);
        }
    }

    /**
     * Tomcat splits {@code charset} out of {@code Content-Type} and writes it back as {@code ;charset=} with no
     * space. Go's header keeps the caller's spacing. Put the original value back on the coyote response when the
     * container is Tomcat. Once that verbatim type is set, {@code setCharacterEncoding} and {@code setLocale} are
     * ignored so they cannot append a second charset. {@code getWriter} encodes onto this wrapper's output stream
     * and does not call the container's writer. Other containers are left alone.
     */
    private static HttpServletResponse preserveContentType(HttpServletResponse response) {
        return new HttpServletResponseWrapper(response) {
            private String verbatim;
            private boolean usingWriter;
            private PrintWriter writer;

            @Override
            public void setContentType(String type) {
                super.setContentType(type);
                if (type != null) {
                    verbatim = type;
                    restoreTomcatContentType(response, type);
                }
            }

            @Override
            public void setHeader(String name, String value) {
                super.setHeader(name, value);
                if (name != null && name.equalsIgnoreCase("Content-Type") && value != null) {
                    verbatim = value;
                    restoreTomcatContentType(response, value);
                }
            }

            @Override
            public void addHeader(String name, String value) {
                super.addHeader(name, value);
                if (name != null && name.equalsIgnoreCase("Content-Type") && value != null) {
                    verbatim = value;
                    restoreTomcatContentType(response, value);
                }
            }

            @Override
            public void setCharacterEncoding(String charset) {
                if (verbatim != null) {
                    return;
                }
                super.setCharacterEncoding(charset);
            }

            @Override
            public void setLocale(Locale locale) {
                if (verbatim != null) {
                    return;
                }
                super.setLocale(locale);
            }

            @Override
            public PrintWriter getWriter() throws IOException {
                if (writer == null) {
                    if (usingWriter) {
                        throw new IllegalStateException("getOutputStream() already called");
                    }
                    ServletOutputStream stream = getOutputStream();
                    usingWriter = true;
                    writer = new PrintWriter(
                            new java.io.OutputStreamWriter(stream, GoHttp.charsetOf(verbatim != null ? verbatim : getContentType())),
                            false);
                }
                return writer;
            }

            @Override
            public ServletOutputStream getOutputStream() throws IOException {
                if (writer != null) {
                    throw new IllegalStateException("getWriter() already called");
                }
                usingWriter = true;
                return super.getOutputStream();
            }
        };
    }

    private static final class TomcatContentType {
        private static final boolean READY;
        private static final Class<?> FACADE;
        private static final Field RESPONSE;
        private static final Method GET_COYOTE;
        private static final Method SET_TYPE;
        private static final Method SET_HOLDER;
        private static final Object EMPTY;

        static {
            boolean ready = false;
            Class<?> facade = null;
            Field response = null;
            Method coyote = null;
            Method setType = null;
            Method setHolder = null;
            Object empty = null;
            try {
                facade = Class.forName("org.apache.catalina.connector.ResponseFacade");
                response = facade.getDeclaredField("response");
                response.setAccessible(true);
                Class<?> catalina = Class.forName("org.apache.catalina.connector.Response");
                coyote = catalina.getMethod("getCoyoteResponse");
                Class<?> coyoteClass = Class.forName("org.apache.coyote.Response");
                setType = coyoteClass.getMethod("setContentTypeNoCharset", String.class);
                Class<?> holder = Class.forName("org.apache.tomcat.util.buf.CharsetHolder");
                empty = holder.getField("EMPTY").get(null);
                setHolder = coyoteClass.getMethod("setCharsetHolder", holder);
                ready = true;
            } catch (ReflectiveOperationException | LinkageError ignored) {
                ready = false;
            }
            READY = ready;
            FACADE = facade;
            RESPONSE = response;
            GET_COYOTE = coyote;
            SET_TYPE = setType;
            SET_HOLDER = setHolder;
            EMPTY = empty;
        }
    }

    private static void restoreTomcatContentType(HttpServletResponse response, String type) {
        if (!TomcatContentType.READY || type == null) {
            return;
        }
        // A filter registered ahead of this one may have wrapped the facade. Unwrap to reach it, so the
        // restore does not depend on filter order.
        ServletResponse facade = response;
        while (!TomcatContentType.FACADE.isInstance(facade) && facade instanceof ServletResponseWrapper wrapper) {
            facade = wrapper.getResponse();
        }
        if (!TomcatContentType.FACADE.isInstance(facade)) {
            return;
        }
        try {
            Object catalina = TomcatContentType.RESPONSE.get(facade);
            if (catalina == null) {
                return;
            }
            Object coyote = TomcatContentType.GET_COYOTE.invoke(catalina);
            TomcatContentType.SET_TYPE.invoke(coyote, type);
            TomcatContentType.SET_HOLDER.invoke(coyote, TomcatContentType.EMPTY);
        } catch (ReflectiveOperationException ignored) {
            // A Tomcat build without these members. The servlet header stands.
        }
    }
}
