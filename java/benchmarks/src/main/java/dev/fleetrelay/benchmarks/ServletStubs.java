package dev.fleetrelay.benchmarks;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletOutputStream;
import jakarta.servlet.ServletRequest;
import jakarta.servlet.ServletResponse;
import jakarta.servlet.WriteListener;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletRequestWrapper;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.servlet.http.HttpServletResponseWrapper;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Proxy;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

/**
 * The smallest request, response and chain the filter benchmark needs. Each wraps a proxy that throws on every
 * method the stub does not implement, so a filter path that touches anything else fails the setup check instead of
 * measuring a silent default. The stubs are reused across invocations by one thread;
 * {@link Response#clearForNextRequest()} restores the response.
 */
final class ServletStubs {

    private ServletStubs() {}

    static <T> T unsupported(Class<T> type) {
        InvocationHandler handler = (self, method, args) -> {
            String name = method.getName();
            if (name.equals("hashCode") && method.getParameterCount() == 0) {
                return Integer.valueOf(System.identityHashCode(self));
            }
            if (name.equals("equals") && method.getParameterCount() == 1) {
                return Boolean.valueOf(self == args[0]);
            }
            if (name.equals("toString") && method.getParameterCount() == 0) {
                return type.getSimpleName() + " stub";
            }
            throw new UnsupportedOperationException("stub " + type.getSimpleName() + "." + name);
        };
        Object proxy = Proxy.newProxyInstance(ServletStubs.class.getClassLoader(), new Class<?>[] {type}, handler);
        return type.cast(proxy);
    }

    /** A request line: method, raw path, raw query (null when there is none), empty context path. */
    static final class Request extends HttpServletRequestWrapper {
        private final String method;
        private final String uri;
        private final String query;

        Request(String method, String uri, String query) {
            super(unsupported(HttpServletRequest.class));
            this.method = method;
            this.uri = uri;
            this.query = query;
        }

        @Override
        public String getMethod() {
            return method;
        }

        @Override
        public String getRequestURI() {
            return uri;
        }

        @Override
        public String getContextPath() {
            return "";
        }

        @Override
        public String getQueryString() {
            return query;
        }
    }

    /** Status, headers, content type and body bytes, as a container would hold them before commit. */
    static final class Response extends HttpServletResponseWrapper {
        private final Map<String, String> headers = new HashMap<>();
        private final Body body = new Body();
        private int status = 200;
        private String contentType;

        Response() {
            super(unsupported(HttpServletResponse.class));
        }

        void clearForNextRequest() {
            status = 200;
            contentType = null;
            if (!headers.isEmpty()) {
                headers.clear();
            }
            body.bytes.reset();
        }

        byte[] body() {
            return body.bytes.toByteArray();
        }

        int bodyLength() {
            return body.bytes.size();
        }

        @Override
        public void setStatus(int sc) {
            status = sc;
        }

        @Override
        public int getStatus() {
            return status;
        }

        @Override
        public void setHeader(String name, String value) {
            if ("Content-Type".equalsIgnoreCase(name)) {
                contentType = value;
            } else if (value == null) {
                headers.remove(name);
            } else {
                headers.put(name, value);
            }
        }

        @Override
        public void addHeader(String name, String value) {
            setHeader(name, value);
        }

        @Override
        public void setIntHeader(String name, int value) {
            setHeader(name, Integer.toString(value));
        }

        @Override
        public String getHeader(String name) {
            return "Content-Type".equalsIgnoreCase(name) ? contentType : headers.get(name);
        }

        @Override
        public boolean containsHeader(String name) {
            return getHeader(name) != null;
        }

        @Override
        public void setContentType(String type) {
            contentType = type;
        }

        @Override
        public String getContentType() {
            return contentType;
        }

        @Override
        public void setCharacterEncoding(String charset) {
            // The filter keeps the caller's Content-Type verbatim; the stub does not split a charset out of it.
        }

        @Override
        public String getCharacterEncoding() {
            return "ISO-8859-1";
        }

        @Override
        public void setLocale(Locale locale) {
            // Not used by the filter path.
        }

        @Override
        public void setContentLength(int len) {
            setHeader("Content-Length", Integer.toString(len));
        }

        @Override
        public void setContentLengthLong(long len) {
            setHeader("Content-Length", Long.toString(len));
        }

        @Override
        public ServletOutputStream getOutputStream() {
            return body;
        }

        @Override
        public void flushBuffer() {
            // Nothing is buffered outside the body.
        }

        @Override
        public boolean isCommitted() {
            return false;
        }
    }

    static final class Body extends ServletOutputStream {
        final ByteArrayOutputStream bytes = new ByteArrayOutputStream(64);

        @Override
        public boolean isReady() {
            return true;
        }

        @Override
        public void setWriteListener(WriteListener writeListener) {
            throw new UnsupportedOperationException();
        }

        @Override
        public void write(int b) {
            bytes.write(b);
        }

        @Override
        public void write(byte[] b, int off, int len) {
            bytes.write(b, off, len);
        }
    }

    /**
     * The handler behind the filter on a match: the gateway's probe servlet writes {@code {"status":"ok"}} to the
     * output stream without setting a content type (stream-gateway GatewayProbeServlet.java:31, :60), so the
     * filter's sniffing wrapper sets it.
     */
    static final class Chain implements FilterChain {
        static final byte[] BODY = "{\"status\":\"ok\"}".getBytes(java.nio.charset.StandardCharsets.UTF_8);

        int calls;

        @Override
        public void doFilter(ServletRequest request, ServletResponse response) throws IOException {
            calls++;
            response.getOutputStream().write(BODY);
        }
    }
}
