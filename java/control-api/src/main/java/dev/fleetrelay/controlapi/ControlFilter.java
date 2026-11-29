package dev.fleetrelay.controlapi;

import dev.fleetrelay.runtime.GoHttp;
import dev.fleetrelay.runtime.GoMux;
import dev.fleetrelay.runtime.GoMuxFilter;
import jakarta.servlet.Filter;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ReadListener;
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
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.Map;

/**
 * The only registered filter. It runs P2-2's {@link GoMuxFilter} (Go 1.22 {@code ServeMux}: 404, 405, 307, HEAD) and
 * adds what {@code net/http}'s {@code chunkWriter.writeHeader} does to every response, which Tomcat does not:
 *
 * <ul>
 *   <li>{@code Connection: close} when the 1 MiB cap was hit, when an {@code Expect: 100-continue} body was not read
 *       to its end, when 256 KiB or more of a {@code Content-Length} body is left unread, or when draining
 *       {@code 256<<10 + 1} bytes of a chunked body does not reach its end;
 *   <li>Go's {@code Content-Length} on a HEAD that the mux answers with 404 or 405 ({@code GoMuxFilter} drops it).
 * </ul>
 *
 * <p>{@link BodyTail#settle} runs once, before the first byte, flush, close, {@code sendError} or
 * {@code sendRedirect} reaches the container, or after the chain when nothing committed. Otherwise Tomcat swallows
 * the rest of the body (at most {@code max-swallow-size}) and keeps the connection, as Go discards it. A closed
 * reply without a length keeps Go's chunked framing (empty trailer fields make Tomcat chunk it).
 */
final class ControlFilter implements Filter {

    static final long MAX_POST_HANDLER_READ_BYTES = 256 << 10;

    /** {@code "HTTP/1.1 " + publicErr + errorHeaders + publicErr} in {@code conn.serve} for a malformed request. */
    static final byte[] GO_MALFORMED_REQUEST = ("HTTP/1.1 400 Bad Request\r\nContent-Type: text/plain; charset=utf-8\r\n"
            + "Connection: close\r\n\r\n400 Bad Request").getBytes(StandardCharsets.US_ASCII);

    /** Go's {@code hasToken}: an ASCII case-insensitive token bounded by space, comma or tab. */
    static boolean hasToken(String v, String token) {
        if (token.length() > v.length() || token.isEmpty()) {
            return false;
        }
        if (v.equals(token)) {
            return true;
        }
        for (int sp = 0; sp <= v.length() - token.length(); sp++) {
            char b = v.charAt(sp);
            if (b != token.charAt(0) && (b | 0x20) != token.charAt(0)) {
                continue;
            }
            if (sp > 0 && !isTokenBoundary(v.charAt(sp - 1))) {
                continue;
            }
            int endPos = sp + token.length();
            if (endPos != v.length() && !isTokenBoundary(v.charAt(endPos))) {
                continue;
            }
            if (asciiEqualFold(v.substring(sp, endPos), token)) {
                return true;
            }
        }
        return false;
    }

    private static boolean isTokenBoundary(char b) {
        return b == ' ' || b == ',' || b == '\t';
    }

    /** {@code ascii.EqualFold}: only ASCII letters fold; any byte at or above 0x80 must match exactly. */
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

    private final GoMux mux;
    private final GoMuxFilter inner;

    ControlFilter(GoMux mux) {
        this.mux = mux;
        this.inner = new GoMuxFilter(mux);
    }

    @Override
    public void doFilter(ServletRequest request, ServletResponse response, FilterChain chain)
            throws IOException, ServletException {
        HttpServletRequest http = (HttpServletRequest) request;
        HttpServletResponse httpResponse = (HttpServletResponse) response;
        if (http.getProtocol().isEmpty()) {
            // HTTP/0.9: Tomcat serves it and writes only the body. Go's readRequest rejects the request line
            // ("malformed HTTP request") with its plain 400 and closes; those are exactly the bytes written here.
            httpResponse.getOutputStream().write(GO_MALFORMED_REQUEST);
            return;
        }
        if (!"HTTP/1.1".equals(http.getProtocol())) {
            // Go's conn.serve: any non-empty Expect without the 100-continue token gets 417 and a close before the
            // handler, whatever the version. Tomcat checks Expect only on HTTP/1.1 (that case is D-13).
            String expect = http.getHeader("Expect");
            if (expect != null && !expect.isEmpty() && !hasToken(expect, "100-continue")) {
                httpResponse.setHeader("Connection", "close");
                httpResponse.setStatus(417);
                if (!"HEAD".equals(http.getMethod())) {
                    httpResponse.setContentLength(0); // Go writes no Content-Length on HEAD
                }
                httpResponse.flushBuffer();
                return;
            }
        }
        GoMux.Decision decision = mux.decide(http.getMethod(), ControlHttp.escapedPath(http), http.getQueryString());
        int headMissLength = -1;
        if ("HEAD".equals(http.getMethod())
                && (decision.kind == GoMux.Kind.NOT_FOUND || decision.kind == GoMux.Kind.METHOD_NOT_ALLOWED)) {
            headMissLength = decisionBodyLength(decision);
        }
        TailRequest tailRequest = new TailRequest(http);
        BodyTail tail = new BodyTail(tailRequest, headMissLength);
        TailResponse tailResponse = new TailResponse(httpResponse, tail);
        try {
            inner.doFilter(tailRequest, tailResponse, chain);
        } finally {
            if (!httpResponse.isCommitted()) {
                tail.settle(httpResponse);
            }
        }
    }

    /** Bytes {@code GoHttp.writeDecision} writes for a GET with this decision (the length Go keeps on HEAD). */
    static int decisionBodyLength(GoMux.Decision decision) {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        ServletOutputStream stream = new ServletOutputStream() {
            @Override
            public boolean isReady() {
                return true;
            }

            @Override
            public void setWriteListener(WriteListener writeListener) {}

            @Override
            public void write(int b) {
                bytes.write(b);
            }
        };
        HttpServletResponse capture = (HttpServletResponse) Proxy.newProxyInstance(
                ControlFilter.class.getClassLoader(), new Class<?>[] {HttpServletResponse.class},
                (proxy, method, args) -> switch (method.getName()) {
                    case "getOutputStream" -> stream;
                    case "isCommitted" -> false;
                    case "hashCode" -> System.identityHashCode(proxy);
                    case "equals" -> proxy == args[0];
                    case "toString" -> "capture";
                    default -> method.getReturnType() == boolean.class ? false
                            : method.getReturnType() == int.class ? 0 : null;
                });
        try {
            GoHttp.writeDecision(capture, "GET", decision);
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
        return bytes.size();
    }

    /** The per-request state behind {@code settle}. */
    static final class BodyTail {
        private final TailRequest request;
        private final int headMissLength;
        private boolean settled;

        BodyTail(TailRequest request, int headMissLength) {
            this.request = request;
            this.headMissLength = headMissLength;
        }

        boolean headMiss() {
            return headMissLength >= 0;
        }

        void settle(HttpServletResponse target) {
            settle(target, false);
        }

        /**
         * @param flushing a flush, flushBuffer or close is committing the response before any body byte: with no
         *     Content-Length, that is the large-body path Go chunks ({@code write} flushes first above 2048 bytes)
         */
        void settle(HttpServletResponse target, boolean flushing) {
            if (settled || target.isCommitted()) {
                settled = true;
                return;
            }
            settled = true;
            if (headMissLength >= 0) {
                target.setContentLength(headMissLength);
            }
            if (closeAfterReply()) {
                target.setHeader("Connection", "close");
                // Tomcat would frame a Connection: close reply without a length by closing the connection; Go
                // still chunks it. Trailer fields (none) make Tomcat chunk regardless (Http11Processor).
                if (flushing && !lengthSet && !"HEAD".equals(request.getMethod())
                        && "HTTP/1.1".equals(request.getProtocol())) {
                    target.setTrailerFields(Map::of);
                }
            }
        }

        private boolean lengthSet;

        void lengthSet() {
            lengthSet = true;
        }

        private boolean closeAfterReply() {
            if (Boolean.TRUE.equals(request.getAttribute(GoDecode.CAP_HIT))) {
                return true;
            }
            long contentLength = request.getContentLengthLong();
            boolean chunked = request.chunked();
            boolean hasBody = contentLength > 0 || chunked;
            if (!hasBody) {
                return false;
            }
            if (expectsContinue() && !request.sawEof()
                    && !Boolean.TRUE.equals(request.getAttribute(GoDecode.INTERNAL_DECODE))) {
                return true;
            }
            if (contentLength > 0) {
                long unread = contentLength - request.consumed();
                // internal() passes Go the same *Request, so decode's MaxBytesReader replaced w.req.Body and
                // writeHeader discards up to 256K+1 bytes: exactly 256 KiB unread reaches EOF and keeps the
                // connection. Other routes keep the *body, and 256 KiB or more unread is tooBig.
                return Boolean.TRUE.equals(request.getAttribute(GoDecode.INTERNAL_DECODE))
                        ? unread > MAX_POST_HANDLER_READ_BYTES
                        : unread >= MAX_POST_HANDLER_READ_BYTES;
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
    }

    /** Counts body bytes read and whether the end of the body was seen ({@code sawEOF}). */
    static final class TailRequest extends HttpServletRequestWrapper {
        private final HttpServletRequest http;
        private CountingInput input;

        TailRequest(HttpServletRequest http) {
            super(http);
            this.http = http;
        }

        boolean chunked() {
            if (http.getContentLengthLong() >= 0) {
                return false;
            }
            String te = http.getHeader("Transfer-Encoding");
            return te != null && te.toLowerCase(Locale.ROOT).contains("chunked");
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
    }

    private static final class CountingInput extends ServletInputStream {
        private final ServletInputStream delegate;
        long consumed;
        boolean eof;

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

    /** Runs {@link BodyTail#settle} before anything commits the container response. */
    static final class TailResponse extends HttpServletResponseWrapper {
        private final HttpServletResponse http;
        private final BodyTail tail;
        private ServletOutputStream stream;
        private PrintWriter writer;

        TailResponse(HttpServletResponse http, BodyTail tail) {
            super(http);
            this.http = http;
            this.tail = tail;
        }

        private void settle() {
            tail.settle(http, false);
        }

        private void settleFlushing() {
            tail.settle(http, true);
        }

        @Override
        public void setHeader(String name, String value) {
            if ("Content-Length".equalsIgnoreCase(name)) {
                if (tail.headMiss()) {
                    return;
                }
                if (value != null) {
                    tail.lengthSet();
                }
            }
            super.setHeader(name, value);
        }

        @Override
        public void setContentLength(int len) {
            if (!tail.headMiss()) {
                tail.lengthSet();
                super.setContentLength(len);
            }
        }

        @Override
        public void setContentLengthLong(long len) {
            if (!tail.headMiss()) {
                tail.lengthSet();
                super.setContentLengthLong(len);
            }
        }

        @Override
        public void flushBuffer() throws IOException {
            settleFlushing();
            super.flushBuffer();
        }

        @Override
        public void sendError(int sc, String msg) throws IOException {
            settle();
            super.sendError(sc, msg);
        }

        @Override
        public void sendError(int sc) throws IOException {
            settle();
            super.sendError(sc);
        }

        @Override
        public void sendRedirect(String location) throws IOException {
            settle();
            super.sendRedirect(location);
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
                writer = new PrintWriter(new OutputStreamWriter(stream(), StandardCharsets.UTF_8), false);
            }
            return writer;
        }

        private ServletOutputStream stream() throws IOException {
            if (stream == null) {
                ServletOutputStream delegate = http.getOutputStream();
                stream = new ServletOutputStream() {
                    @Override
                    public boolean isReady() {
                        return delegate.isReady();
                    }

                    @Override
                    public void setWriteListener(WriteListener writeListener) {
                        delegate.setWriteListener(writeListener);
                    }

                    @Override
                    public void write(int b) throws IOException {
                        settle();
                        delegate.write(b);
                    }

                    @Override
                    public void write(byte[] b, int off, int len) throws IOException {
                        settle();
                        delegate.write(b, off, len);
                    }

                    @Override
                    public void flush() throws IOException {
                        settleFlushing();
                        delegate.flush();
                    }

                    @Override
                    public void close() throws IOException {
                        settleFlushing();
                        delegate.close();
                    }
                };
            }
            return stream;
        }
    }
}
