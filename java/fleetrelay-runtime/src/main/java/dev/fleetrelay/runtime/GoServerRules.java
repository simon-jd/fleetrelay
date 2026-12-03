package dev.fleetrelay.runtime;

import jakarta.servlet.AsyncContext;
import jakarta.servlet.AsyncListener;
import jakarta.servlet.DispatcherType;
import jakarta.servlet.Filter;
import jakarta.servlet.FilterChain;
import jakarta.servlet.FilterConfig;
import jakarta.servlet.ReadListener;
import jakarta.servlet.ServletContext;
import jakarta.servlet.ServletException;
import jakarta.servlet.ServletInputStream;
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
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.nio.charset.StandardCharsets;
import java.util.EnumSet;
import java.util.Locale;
import java.util.Map;

/**
 * What Go's {@code net/http} server does around a handler that does not read the body, which Tomcat does not.
 * Opt-in for the dispatcher and the stream-gateway. control-api has its own filter and does not register this one.
 *
 * <ul>
 *   <li>an {@code Expect: 100-continue} body that was not read to the end closes the connection;
 *   <li>256 KiB or more left unread of a {@code Content-Length} body closes it ({@code maxPostHandlerReadBytes});
 *   <li>a chunked body that still has data after a drain of {@code 256 KiB + 1} bytes closes it;
 *   <li>a closed HTTP/1.1 reply that has no length is chunked (empty trailer fields), which is how Go frames it;
 *   <li>a body of at most {@link #BUFFER_BEFORE_CHUNKING} bytes is sent with {@code Content-Length}, which is what
 *       Go does when the handler has finished before the first byte reaches the wire ({@code bufferBeforeChunkingSize}).
 * </ul>
 *
 * <p>A small unread body is left for the container to swallow, up to its swallow limit, and the connection stays.
 * That is the same outcome as Go reading the remainder. {@link GoTomcatDefaults#phase2()} skips registration.
 *
 * <p>When the handler goes async (the dispatcher's {@code /readyz} and {@code /metrics}), the reply is settled when
 * the handler flushes or completes, not when the filter chain returns: Go's handler is still running at that point,
 * and the body it writes later is what decides between {@code Content-Length} and chunking. The request hands out an
 * {@link AsyncContext} whose {@code complete()} settles the reply first, so a held body is never dropped.
 */
public final class GoServerRules implements Filter {

    /** Go's {@code maxPostHandlerReadBytes}. At or above this many unread bytes the connection closes. */
    static final long MAX_POST_HANDLER_READ_BYTES = 256L << 10;

    /** Go's {@code bufferBeforeChunkingSize}. A finished body of this size or smaller keeps a Content-Length. */
    static final int BUFFER_BEFORE_CHUNKING = 2048;

    /** Registers the filter ahead of the servlet. No-op on the phase-2 switch. */
    public static void install(ServletContext context) {
        if (GoTomcatDefaults.phase2()) {
            return;
        }
        var registration = context.addFilter("goserverrules", new GoServerRules());
        registration.setAsyncSupported(true);
        registration.addMappingForUrlPatterns(EnumSet.of(DispatcherType.REQUEST), false, "/*");
    }

    @Override
    public void init(FilterConfig filterConfig) {}

    @Override
    public void doFilter(ServletRequest request, ServletResponse response, FilterChain chain)
            throws IOException, ServletException {
        if (!(request instanceof HttpServletRequest http) || !(response instanceof HttpServletResponse httpResponse)) {
            chain.doFilter(request, response);
            return;
        }
        CountingRequest counting = new CountingRequest(http);
        RulesResponse wrapped = new RulesResponse(httpResponse, counting);
        counting.rules = wrapped;
        try {
            chain.doFilter(counting, wrapped);
        } finally {
            // An async handler settles the reply itself, through flushBuffer or AsyncContext.complete().
            if (!http.isAsyncStarted() && !httpResponse.isCommitted()) {
                wrapped.finish();
            }
        }
    }

    /** Go's {@code hasToken}: an ASCII case-insensitive token bounded by space, comma or tab. */
    static boolean hasToken(String value, String token) {
        if (token.isEmpty() || token.length() > value.length()) {
            return false;
        }
        if (value.equals(token)) {
            return true;
        }
        for (int start = 0; start <= value.length() - token.length(); start++) {
            char b = value.charAt(start);
            if (b != token.charAt(0) && (b | 0x20) != token.charAt(0)) {
                continue;
            }
            if (start > 0 && !isTokenBoundary(value.charAt(start - 1))) {
                continue;
            }
            int end = start + token.length();
            if (end != value.length() && !isTokenBoundary(value.charAt(end))) {
                continue;
            }
            if (asciiEqualFold(value.substring(start, end), token)) {
                return true;
            }
        }
        return false;
    }

    private static boolean isTokenBoundary(char b) {
        return b == ' ' || b == ',' || b == '\t';
    }

    private static boolean asciiEqualFold(String a, String b) {
        if (a.length() != b.length()) {
            return false;
        }
        for (int i = 0; i < a.length(); i++) {
            char x = a.charAt(i);
            char y = b.charAt(i);
            if (x >= 'A' && x <= 'Z') {
                x += 'a' - 'A';
            }
            if (y >= 'A' && y <= 'Z') {
                y += 'a' - 'A';
            }
            if (x != y) {
                return false;
            }
        }
        return true;
    }

    /** Counts body bytes the handler read and whether the end was seen. */
    static final class CountingRequest extends HttpServletRequestWrapper {
        private final HttpServletRequest http;
        private CountingInput input;
        private RulesResponse rules;

        CountingRequest(HttpServletRequest http) {
            super(http);
            this.http = http;
        }

        boolean chunked() {
            if (http.getContentLengthLong() >= 0) {
                return false;
            }
            String encoding = http.getHeader("Transfer-Encoding");
            return encoding != null && encoding.toLowerCase(Locale.ROOT).contains("chunked");
        }

        long consumed() {
            return input == null ? 0 : input.consumed;
        }

        boolean sawEof() {
            if (input == null) {
                return false;
            }
            long contentLength = http.getContentLengthLong();
            return input.eof || (contentLength >= 0 && input.consumed >= contentLength);
        }

        @Override
        public ServletInputStream getInputStream() throws IOException {
            if (input == null) {
                input = new CountingInput(http.getInputStream());
            }
            return input;
        }

        @Override
        public AsyncContext startAsync() {
            return new SettlingAsync(super.startAsync(), rules);
        }

        @Override
        public AsyncContext startAsync(ServletRequest request, ServletResponse response) {
            return new SettlingAsync(super.startAsync(request, response), rules);
        }

        @Override
        public AsyncContext getAsyncContext() {
            return new SettlingAsync(super.getAsyncContext(), rules);
        }
    }

    /** Delegates every call. {@code complete()} first settles and writes a body the rules still hold. */
    private record SettlingAsync(AsyncContext delegate, RulesResponse rules) implements AsyncContext {
        @Override
        public ServletRequest getRequest() {
            return delegate.getRequest();
        }

        @Override
        public ServletResponse getResponse() {
            return delegate.getResponse();
        }

        @Override
        public boolean hasOriginalRequestAndResponse() {
            return delegate.hasOriginalRequestAndResponse();
        }

        @Override
        public void dispatch() {
            delegate.dispatch();
        }

        @Override
        public void dispatch(String path) {
            delegate.dispatch(path);
        }

        @Override
        public void dispatch(ServletContext context, String path) {
            delegate.dispatch(context, path);
        }

        @Override
        public void complete() {
            if (rules != null) {
                try {
                    rules.finish();
                } catch (IOException e) {
                    // The client is gone. Completing still releases the request.
                }
            }
            delegate.complete();
        }

        @Override
        public void start(Runnable run) {
            delegate.start(run);
        }

        @Override
        public void addListener(AsyncListener listener) {
            delegate.addListener(listener);
        }

        @Override
        public void addListener(AsyncListener listener, ServletRequest request, ServletResponse response) {
            delegate.addListener(listener, request, response);
        }

        @Override
        public <T extends AsyncListener> T createListener(Class<T> clazz) throws jakarta.servlet.ServletException {
            return delegate.createListener(clazz);
        }

        @Override
        public void setTimeout(long timeout) {
            delegate.setTimeout(timeout);
        }

        @Override
        public long getTimeout() {
            return delegate.getTimeout();
        }
    }

    private static final class CountingInput extends ServletInputStream {
        private final ServletInputStream delegate;
        private long consumed;
        private boolean eof;

        CountingInput(ServletInputStream delegate) {
            this.delegate = delegate;
        }

        @Override
        public int read() throws IOException {
            int b = delegate.read();
            if (b < 0) {
                eof = true;
            } else {
                consumed++;
            }
            return b;
        }

        @Override
        public int read(byte[] b, int off, int len) throws IOException {
            int n = delegate.read(b, off, len);
            if (n < 0) {
                eof = true;
            } else {
                consumed += n;
            }
            return n;
        }

        @Override
        public int available() throws IOException {
            return delegate.available();
        }

        @Override
        public boolean isFinished() {
            return delegate.isFinished();
        }

        @Override
        public boolean isReady() {
            return delegate.isReady();
        }

        @Override
        public void setReadListener(ReadListener readListener) {
            delegate.setReadListener(readListener);
        }
    }

    /** Settles once, before the first byte or flush reaches the container. */
    static final class RulesResponse extends HttpServletResponseWrapper {
        private final HttpServletResponse http;
        private final CountingRequest request;
        private ServletOutputStream stream;
        private PrintWriter writer;
        private final ByteArrayOutputStream held = new ByteArrayOutputStream();
        /** Read on the container thread after the chain and set by an async handler's thread. */
        private volatile boolean finished;
        private boolean spilled;
        private boolean lengthSet;
        private Boolean close;
        private boolean flushingWriter;

        RulesResponse(HttpServletResponse http, CountingRequest request) {
            super(http);
            this.http = http;
            this.request = request;
        }

        /**
         * Sends a buffered body with Content-Length when it still fits in Go's pre-chunk buffer.
         * A larger body is chunked, including when the connection will close: Tomcat would otherwise
         * use identity framing and delimit the body by the close.
         */
        synchronized void finish() throws IOException {
            if (finished) {
                return;
            }
            if (writer != null && !flushingWriter) {
                // Characters the handler left in the writer's encoder belong to the held body. The writer's flush
                // ends in stream().flush(), which does nothing while flushingWriter is set: flushing the container
                // stream here would commit the reply, and a sendError() that called finish() would then find a
                // committed 200.
                flushingWriter = true;
                try {
                    writer.flush();
                } finally {
                    flushingWriter = false;
                }
            }
            finished = true;
            if (spilled || http.isCommitted()) {
                return;
            }
            if (closing() && !http.isCommitted()) {
                http.setHeader("Connection", "close");
            }
            if (held.size() == 0) {
                return;
            }
            if (!lengthSet && bodyAllowed(http.getStatus()) && !"HEAD".equals(request.getMethod())) {
                http.setContentLength(held.size());
            }
            byte[] pending = held.toByteArray();
            held.reset();
            writeThrough(pending, 0, pending.length);
        }

        /** Past the pre-chunk buffer: chunk from here, the way Go does once the handler is still writing. */
        private void spill() throws IOException {
            if (spilled) {
                return;
            }
            spilled = true;
            if (!http.isCommitted()) {
                if (closing()) {
                    http.setHeader("Connection", "close");
                }
                if (!lengthSet && !"HEAD".equals(request.getMethod()) && "HTTP/1.1".equals(request.getProtocol())) {
                    http.setTrailerFields(Map::of);
                }
            }
            byte[] pending = held.toByteArray();
            held.reset();
            if (pending.length > 0) {
                writeThrough(pending, 0, pending.length);
            }
        }

        private boolean closing() {
            if (close == null) {
                close = closeAfterReply();
            }
            return close;
        }

        private static boolean bodyAllowed(int status) {
            return status >= 200 && status != 204 && status != 304;
        }

        private boolean closeAfterReply() {
            long contentLength = request.getContentLengthLong();
            boolean chunked = request.chunked();
            if (contentLength <= 0 && !chunked) {
                return false;
            }
            if (expectsContinue() && !request.sawEof()) {
                return true;
            }
            if (contentLength > 0) {
                long unread = contentLength - request.consumed();
                return unread >= MAX_POST_HANDLER_READ_BYTES;
            }
            if (request.sawEof()) {
                return false;
            }
            try {
                long left = MAX_POST_HANDLER_READ_BYTES + 1;
                byte[] scratch = new byte[8192];
                ServletInputStream in = request.getInputStream();
                while (left > 0) {
                    int n = in.read(scratch, 0, (int) Math.min(scratch.length, left));
                    if (n < 0) {
                        return false;
                    }
                    left -= n;
                }
                return true;
            } catch (IOException e) {
                return true;
            }
        }

        private boolean expectsContinue() {
            if (!"HTTP/1.1".equals(request.getProtocol())) {
                return false;
            }
            String expect = request.getHeader("Expect");
            return expect != null && hasToken(expect, "100-continue");
        }

        @Override
        public void setHeader(String name, String value) {
            if (name != null && name.equalsIgnoreCase("Content-Length") && value != null) {
                lengthSet = true;
            }
            super.setHeader(name, value);
        }

        @Override
        public void setContentLength(int len) {
            lengthSet = true;
            super.setContentLength(len);
        }

        @Override
        public void setContentLengthLong(long len) {
            lengthSet = true;
            super.setContentLengthLong(len);
        }

        @Override
        public void flushBuffer() throws IOException {
            finish();
            super.flushBuffer();
        }

        @Override
        public void sendError(int sc, String msg) throws IOException {
            finish();
            super.sendError(sc, msg);
        }

        @Override
        public void sendError(int sc) throws IOException {
            finish();
            super.sendError(sc);
        }

        @Override
        public ServletOutputStream getOutputStream() throws IOException {
            if (writer != null) {
                throw new IllegalStateException("getWriter() already called");
            }
            return stream();
        }

        @Override
        public PrintWriter getWriter() throws IOException {
            if (writer == null) {
                if (stream != null) {
                    throw new IllegalStateException("getOutputStream() already called");
                }
                // UTF-8 regardless of the response charset. On the dispatcher and the gateway GoMuxFilter sits
                // inside this filter and encodes its own writer onto getOutputStream(), so this writer is reached
                // only by a filter or servlet placed directly behind GoServerRules.
                writer = new PrintWriter(new OutputStreamWriter(stream(), StandardCharsets.UTF_8), false);
            }
            return writer;
        }

        private void accept(byte[] data, int off, int len) throws IOException {
            if (len <= 0) {
                return;
            }
            if (spilled || finished) {
                writeThrough(data, off, len);
                return;
            }
            held.write(data, off, len);
            if (held.size() > BUFFER_BEFORE_CHUNKING) {
                spill();
            }
        }

        private void writeThrough(byte[] data, int off, int len) throws IOException {
            http.getOutputStream().write(data, off, len);
        }

        private ServletOutputStream stream() {
            if (stream == null) {
                stream = new ServletOutputStream() {
                    @Override
                    public boolean isReady() {
                        return true;
                    }

                    @Override
                    public void setWriteListener(WriteListener writeListener) {
                        throw new UnsupportedOperationException();
                    }

                    @Override
                    public void write(int b) throws IOException {
                        accept(new byte[] {(byte) b}, 0, 1);
                    }

                    @Override
                    public void write(byte[] data, int off, int len) throws IOException {
                        accept(data, off, len);
                    }

                    @Override
                    public void flush() throws IOException {
                        if (flushingWriter) {
                            return;
                        }
                        finish();
                        http.getOutputStream().flush();
                    }

                    @Override
                    public void close() throws IOException {
                        flush();
                    }
                };
            }
            return stream;
        }
    }
}
