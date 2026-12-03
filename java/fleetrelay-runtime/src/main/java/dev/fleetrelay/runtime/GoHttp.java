package dev.fleetrelay.runtime;

import jakarta.servlet.ServletOutputStream;
import jakarta.servlet.WriteListener;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.servlet.http.HttpServletResponseWrapper;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;

/** Go {@code http.Error}, {@code http.Redirect} body rules, and {@code DetectContentType}. */
public final class GoHttp {

    private GoHttp() {}

    public static String detectContentType(byte[] data) {
        return Sniff.detect(data);
    }

    public static void error(HttpServletResponse response, String message, int code) throws IOException {
        response.setHeader("Content-Length", null);
        response.setContentType("text/plain; charset=utf-8");
        response.setHeader("X-Content-Type-Options", "nosniff");
        response.setStatus(code);
        response.getOutputStream().write((message + "\n").getBytes(StandardCharsets.UTF_8));
    }

    public static void redirect(HttpServletResponse response, String method, String location) throws IOException {
        response.setHeader("Location", location);
        if ("GET".equals(method) || "HEAD".equals(method)) {
            response.setContentType("text/html; charset=utf-8");
        }
        response.setStatus(307);
        if ("GET".equals(method)) {
            String body = "<a href=\"" + htmlEscape(location) + "\">Temporary Redirect</a>.\n\n";
            response.getOutputStream().write(body.getBytes(StandardCharsets.UTF_8));
        }
    }

    public static void writeDecision(HttpServletResponse response, String method, GoMux.Decision decision)
            throws IOException {
        switch (decision.kind) {
            case REDIRECT -> redirect(response, method, decision.location);
            case NOT_FOUND -> error(response, "404 page not found", 404);
            case METHOD_NOT_ALLOWED -> {
                response.setHeader("Allow", decision.allow);
                error(response, "Method Not Allowed", 405);
            }
            case MATCH -> throw new IllegalArgumentException("match is handled by the chain");
        }
    }

    static String htmlEscape(String value) {
        StringBuilder out = new StringBuilder(value.length());
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            switch (c) {
                case '&' -> out.append("&amp;");
                case '<' -> out.append("&lt;");
                case '>' -> out.append("&gt;");
                case '"' -> out.append("&#34;");
                case '\'' -> out.append("&#39;");
                default -> out.append(c);
            }
        }
        return out.toString();
    }

    /**
     * Sniffs the first non-empty write when content type and content encoding are both unset.
     * {@code getWriter} encodes onto that stream. {@code flush} and {@code close} reach the delegate.
     */
    public static HttpServletResponse sniffing(HttpServletResponse response) {
        return new SniffingResponse(response);
    }

    /** Forwards headers and status and drops the body. Sniff still sees the bytes when wrapped outside. */
    public static HttpServletResponse discardingBody(HttpServletResponse response) {
        return discardingBody(response, false);
    }

    /**
     * Same as {@link #discardingBody(HttpServletResponse)}. When {@code countLength} is true, the discarded bytes
     * become {@code Content-Length} on flush, which is what Go sends for HEAD. The default leaves the length unset.
     */
    public static HttpServletResponse discardingBody(HttpServletResponse response, boolean countLength) {
        return new DiscardingResponse(response, countLength);
    }

    /** Flushes a writer created by {@link #sniffing} so its bytes reach the delegate before the container commits. */
    static void finish(HttpServletResponse response) throws IOException {
        if (response instanceof SniffingResponse sniffing) {
            sniffing.finish();
        }
    }

    static Charset charsetOf(String contentType) {
        if (contentType == null) {
            return StandardCharsets.UTF_8;
        }
        for (String part : contentType.split(";")) {
            String item = part.trim();
            if (item.length() >= 8 && item.regionMatches(true, 0, "charset=", 0, 8)) {
                String name = item.substring(8).trim();
                if (name.length() >= 2 && name.charAt(0) == '"' && name.charAt(name.length() - 1) == '"') {
                    name = name.substring(1, name.length() - 1);
                }
                try {
                    return Charset.forName(name);
                } catch (IllegalArgumentException ignored) {
                    return StandardCharsets.UTF_8;
                }
            }
        }
        return StandardCharsets.UTF_8;
    }

    private static PrintWriter writerOn(ServletOutputStream stream, String contentType) {
        return new PrintWriter(new OutputStreamWriter(stream, charsetOf(contentType)), false);
    }

    private static final class SniffingResponse extends HttpServletResponseWrapper {
        private boolean sniffed;
        private boolean usingWriter;
        private ServletOutputStream stream;
        private PrintWriter writer;

        private SniffingResponse(HttpServletResponse response) {
            super(response);
        }

        @Override
        public ServletOutputStream getOutputStream() throws IOException {
            if (usingWriter) {
                throw new IllegalStateException("getWriter() already called");
            }
            return openStream();
        }

        @Override
        public PrintWriter getWriter() throws IOException {
            if (writer == null) {
                if (stream != null) {
                    throw new IllegalStateException("getOutputStream() already called");
                }
                usingWriter = true;
                writer = writerOn(openStream(), getContentType());
            }
            return writer;
        }

        @Override
        public void flushBuffer() throws IOException {
            finish();
        }

        private void finish() throws IOException {
            if (writer != null) {
                writer.flush();
                if (writer.checkError()) {
                    throw new IOException("writer failed");
                }
                return;
            }
            if (stream != null) {
                stream.flush();
            }
        }

        private ServletOutputStream openStream() throws IOException {
            if (stream != null) {
                return stream;
            }
            ServletOutputStream delegate = getResponse().getOutputStream();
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
                    sniff(new byte[] {(byte) b});
                    delegate.write(b);
                }

                @Override
                public void write(byte[] buf, int off, int len) throws IOException {
                    if (len > 0) {
                        byte[] slice = new byte[len];
                        System.arraycopy(buf, off, slice, 0, len);
                        sniff(slice);
                    }
                    delegate.write(buf, off, len);
                }

                @Override
                public void flush() throws IOException {
                    delegate.flush();
                }

                @Override
                public void close() throws IOException {
                    flush();
                    delegate.close();
                }
            };
            return stream;
        }

        private void sniff(byte[] bytes) {
            if (sniffed || bytes.length == 0) {
                return;
            }
            sniffed = true;
            if (getContentType() != null || getHeader("Content-Encoding") != null) {
                return;
            }
            setContentType(detectContentType(bytes));
        }
    }

    private static final class DiscardingResponse extends HttpServletResponseWrapper {
        private final boolean countLength;
        private boolean usingWriter;
        private ServletOutputStream stream;
        private PrintWriter writer;
        private int count;
        private boolean sawWrite;
        private boolean lengthApplied;

        private DiscardingResponse(HttpServletResponse response, boolean countLength) {
            super(response);
            this.countLength = countLength;
        }

        @Override
        public ServletOutputStream getOutputStream() {
            if (usingWriter) {
                throw new IllegalStateException("getWriter() already called");
            }
            return openStream();
        }

        @Override
        public PrintWriter getWriter() {
            if (writer == null) {
                if (stream != null) {
                    throw new IllegalStateException("getOutputStream() already called");
                }
                usingWriter = true;
                writer = writerOn(openStream(), getContentType());
            }
            return writer;
        }

        @Override
        public void flushBuffer() throws IOException {
            if (writer != null) {
                writer.flush();
                if (writer.checkError()) {
                    throw new IOException("writer failed");
                }
                applyLength();
                return;
            }
            if (stream != null) {
                stream.flush();
                return;
            }
            applyLength();
            super.flushBuffer();
        }

        private void applyLength() {
            if (!countLength || lengthApplied || !sawWrite) {
                return;
            }
            lengthApplied = true;
            HttpServletResponse delegate = (HttpServletResponse) getResponse();
            if (delegate.getHeader("Content-Length") == null) {
                delegate.setContentLength(count);
            }
        }

        private ServletOutputStream openStream() {
            if (stream != null) {
                return stream;
            }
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
                public void write(int b) {
                    if (countLength) {
                        sawWrite = true;
                        count++;
                    }
                }

                @Override
                public void write(byte[] buf, int off, int len) {
                    if (countLength && len > 0) {
                        sawWrite = true;
                        count += len;
                    }
                }

                @Override
                public void flush() throws IOException {
                    applyLength();
                    ((HttpServletResponse) getResponse()).flushBuffer();
                }

                @Override
                public void close() throws IOException {
                    flush();
                }
            };
            return stream;
        }
    }

}
