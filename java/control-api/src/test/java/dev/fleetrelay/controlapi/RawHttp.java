package dev.fleetrelay.controlapi;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.core.Presence;
import dev.fleetrelay.core.Store;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/** Raw HTTP/1.1 over a socket, so status lines, field order, framing and connection reuse stay visible. */
final class RawHttp {

    static final Wiring.Tokens DEV_TOKENS =
            new Wiring.Tokens("dev-internal-only", "dev-operator-token", "dev-viewer-token");

    private RawHttp() {}

    @FunctionalInterface
    interface IoAction {
        void run() throws IOException;
    }

    record Response(String statusLine, List<String[]> headers, byte[] body, String framing, List<String> interim) {
        int status() {
            return Integer.parseInt(statusLine.split(" ")[1]);
        }

        String header(String name) {
            for (String[] h : headers) {
                if (h[0].equalsIgnoreCase(name)) {
                    return h[1];
                }
            }
            return null;
        }

        long count(String name) {
            return headers.stream().filter(h -> h[0].equalsIgnoreCase(name)).count();
        }

        String text() {
            return new String(body, StandardCharsets.UTF_8);
        }

        boolean persistent() {
            boolean keepAlive = false;
            for (String[] h : headers) {
                if (h[0].equalsIgnoreCase("Connection")) {
                    for (String token : h[1].split(",")) {
                        if (token.trim().equalsIgnoreCase("close")) {
                            return false;
                        }
                        keepAlive |= token.trim().equalsIgnoreCase("keep-alive");
                    }
                }
            }
            return !framing.equals("none") && (statusLine.startsWith("HTTP/1.1 ")
                    || (statusLine.startsWith("HTTP/1.0 ") && keepAlive));
        }

        boolean close() {
            return "close".equalsIgnoreCase(header("Connection"));
        }
    }

    /** Direct GET progress survives a timeout in the status line, headers or body. */
    static final class ProbeRead {
        // RFC 9112 §7.1.1 extensions use RFC 9110 tokens and quoted strings.
        // line() maps each wire octet to one ISO-8859-1 character.
        private static final String TOKEN = "[!#$%&'*+.^_`|~0-9A-Za-z-]++";
        private static final String QUOTED_TEXT = "[\\t\\x20-\\x21\\x23-\\x5b\\x5d-\\x7e\\x80-\\xff]";
        private static final String QUOTED_PAIR = "\\\\[\\t\\x20-\\x7e\\x80-\\xff]";
        private static final String QUOTED_STRING = "\"(?:" + QUOTED_TEXT + "|" + QUOTED_PAIR + ")*+\"";
        private static final String EXTENSION = "[ \\t]*+;[ \\t]*+" + TOKEN
                + "(?:[ \\t]*+=[ \\t]*+(?:" + TOKEN + "|" + QUOTED_STRING + "))?";
        private static final java.util.regex.Pattern CHUNK_SIZE = java.util.regex.Pattern.compile(
                "([0-9A-Fa-f]++)(?:" + EXTENSION + ")*+");
        private static final java.util.regex.Pattern STATUS = java.util.regex.Pattern.compile(
                "HTTP/1\\.[01] [1-5][0-9]{2} [\\t\\x20-\\x7e\\x80-\\xff]*");
        String phase = "waiting";
        int finalStatus = -1;

        int chunkSize(String line) throws IOException {
            var match = CHUNK_SIZE.matcher(line);
            if (!match.matches()) {
                throw new IOException("invalid chunk size");
            }
            return Integer.parseInt(match.group(1), 16);
        }

        void statusLine(String line) throws IOException {
            if (!STATUS.matcher(line).matches()) {
                throw new IOException("invalid HTTP status line");
            }
            int code = Integer.parseInt(line.substring(9, 12));
            if (code >= 200) {
                finalStatus = code;
            }
            phase = "headers";
        }
    }

    /** One connection: write requests, read responses, then report whether the server closed within 1 s. */
    static final class Conn implements AutoCloseable {
        final Socket socket;
        final InputStream in;
        final OutputStream out;
        private final ByteArrayOutputStream buf = new ByteArrayOutputStream();
        private byte[] pending = new byte[0];

        Conn(int port) throws IOException {
            this(new Socket("127.0.0.1", port));
        }

        Conn(Socket socket) throws IOException {
            this.socket = socket;
            socket.setSoTimeout(15_000);
            in = socket.getInputStream();
            out = socket.getOutputStream();
        }

        void send(byte[] data) throws IOException {
            out.write(data);
            out.flush();
        }

        /** Writes from another thread so a large body cannot deadlock against an early response. */
        void sendAsync(byte[] data) {
            Thread.ofVirtual().start(() -> {
                try {
                    send(data);
                } catch (IOException ignored) {
                    // the server may close early
                }
            });
        }

        Response read(String method) throws IOException {
            return read(method, null);
        }

        /** Reads one final response; {@code onInterim} runs after each 1xx (e.g. to send a withheld body). */
        Response read(String method, IoAction onInterim) throws IOException {
            return read(method, onInterim, null, null);
        }

        Response readLoadResponse(java.util.function.IntConsumer progress) throws IOException {
            try {
                return read("GET", null, progress, null);
            } catch (IllegalArgumentException | IndexOutOfBoundsException e) {
                throw new IOException("malformed HTTP response", e);
            }
        }

        Response readProbe(ProbeRead observation) throws IOException {
            Response response = read("GET", null, ignored -> {}, observation);
            observation.phase = "complete";
            return response;
        }

        private Response read(String method, IoAction onInterim, java.util.function.IntConsumer progress,
                ProbeRead observation) throws IOException {
            List<String> interim = new ArrayList<>();
            while (true) {
                String status = line(observation);
                if (observation != null) {
                    observation.statusLine(status);
                }
                List<String[]> headers = new ArrayList<>();
                for (String l = line(); !l.isEmpty(); l = line()) {
                    int colon = l.indexOf(':');
                    if (progress != null && colon <= 0) {
                        throw new IOException("missing HTTP header name");
                    }
                    headers.add(new String[] {l.substring(0, colon), l.substring(colon + 1).trim()});
                }
                int code = Integer.parseInt(status.split(" ")[1]);
                if (code >= 100 && code < 200) {
                    if (progress != null && code == 101) {
                        throw new IOException("unexpected protocol switch on loader GET");
                    }
                    if (observation != null) {
                        observation.phase = "interim";
                    }
                    interim.add(status);
                    if (onInterim != null) {
                        onInterim.run();
                    }
                    continue;
                }
                if (observation != null) {
                    observation.phase = "body";
                }
                Response head = new Response(status, headers, new byte[0], "none", interim);
                String te = head.header("Transfer-Encoding");
                String cl = head.header("Content-Length");
                if (progress != null && (head.count("Content-Length") > 1
                        || (te != null && (cl != null || head.count("Transfer-Encoding") > 1
                        || !te.equalsIgnoreCase("chunked"))) || (cl != null && !cl.matches("[0-9]+")))) {
                    throw new IOException("ambiguous HTTP response framing");
                }
                String framing = te != null ? "chunked" : cl != null ? "length" : "none";
                byte[] body = new byte[0];
                if (progress != null && (code == 204 || code == 304)) {
                    framing = "no-body";
                } else if (!"HEAD".equals(method)) {
                    if (te != null) {
                        ByteArrayOutputStream b = new ByteArrayOutputStream();
                        while (true) {
                            String chunkLine = line();
                            int size = observation == null ? Integer.parseInt(chunkLine.split(";")[0].trim(), 16)
                                    : observation.chunkSize(chunkLine);
                            if (size == 0) {
                                while (!line().isEmpty()) {
                                    // trailers
                                }
                                break;
                            }
                            if (size < 0) {
                                throw new IOException("invalid chunk size");
                            }
                            b.write(exact(size, progress));
                            byte[] delimiter = exact(2, null);
                            if (progress != null && (delimiter[0] != '\r' || delimiter[1] != '\n')) {
                                throw new IOException("missing chunk delimiter");
                            }
                        }
                        body = b.toByteArray();
                    } else if (cl != null) {
                        body = exact(Integer.parseInt(cl), progress);
                    } else if (progress != null) {
                        body = in.readAllBytes(); // A close-delimited reply can only complete at EOF.
                    }
                }
                return new Response(status, headers, body, framing, interim);
            }
        }

        /** Waits up to {@code millis} for the server to send something. */
        boolean readable(long millis) throws IOException {
            long deadline = System.nanoTime() + millis * 1_000_000L;
            while (System.nanoTime() < deadline) {
                if (in.available() > 0) {
                    return true;
                }
                try {
                    Thread.sleep(5);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return false;
                }
            }
            return in.available() > 0;
        }

        /** True when the server closed (EOF or reset) within 1 s; false when the connection stayed open. */
        boolean closedWithinOneSecond() throws IOException {
            if (pending.length > 0) {
                throw new IllegalStateException("trailing bytes after response: " + pending.length);
            }
            socket.setSoTimeout(1000);
            try {
                int b = in.read();
                if (b >= 0) {
                    throw new IllegalStateException("trailing byte after response: " + b);
                }
                return true;
            } catch (SocketTimeoutException e) {
                return false;
            } catch (IOException e) {
                return true;
            }
        }

        private int nextByte() throws IOException {
            if (pending.length > 0) {
                int b = pending[0] & 0xff;
                byte[] rest = new byte[pending.length - 1];
                System.arraycopy(pending, 1, rest, 0, rest.length);
                pending = rest;
                return b;
            }
            int b = in.read();
            if (b < 0) {
                throw new IOException("connection closed");
            }
            return b;
        }

        private String line() throws IOException {
            return line(null);
        }

        private String line(ProbeRead statusLine) throws IOException {
            buf.reset();
            int prev = -1;
            while (true) {
                int b = nextByte();
                if (statusLine != null) {
                    statusLine.phase = "status-line";
                }
                if (prev == '\r' && b == '\n') {
                    byte[] bytes = buf.toByteArray();
                    return new String(bytes, 0, bytes.length - 1, StandardCharsets.ISO_8859_1);
                }
                buf.write(b);
                prev = b;
            }
        }

        private byte[] exact(int n, java.util.function.IntConsumer progress) throws IOException {
            byte[] out = new byte[n];
            int off = 0;
            while (off < n) {
                int r = in.read(out, off, n - off);
                if (r < 0) {
                    throw new IOException("closed after " + off + " of " + n + " bytes");
                }
                off += r;
                if (progress != null) {
                    progress.accept(r);
                }
            }
            return out;
        }

        @Override
        public void close() throws IOException {
            socket.close();
        }
    }

    static byte[] request(String method, String path, String body, String... headers) {
        return request(method, path, body == null ? null : body.getBytes(StandardCharsets.UTF_8), headers);
    }

    static byte[] request(String method, String path, byte[] body, String... headers) {
        StringBuilder sb = new StringBuilder();
        sb.append(method).append(' ').append(path).append(" HTTP/1.1\r\nHost: 127.0.0.1\r\n");
        for (String h : headers) {
            sb.append(h).append("\r\n");
        }
        if (body != null && !hasHeader(headers, "Transfer-Encoding")) {
            sb.append("Content-Length: ").append(body.length).append("\r\n");
        }
        sb.append("\r\n");
        byte[] head = sb.toString().getBytes(StandardCharsets.ISO_8859_1);
        if (body == null) {
            return head;
        }
        byte[] all = new byte[head.length + body.length];
        System.arraycopy(head, 0, all, 0, head.length);
        System.arraycopy(body, 0, all, head.length, body.length);
        return all;
    }

    static byte[] chunked(byte[] body) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (int i = 0; i < body.length; i += 16384) {
            int n = Math.min(16384, body.length - i);
            out.writeBytes(Integer.toHexString(n).getBytes(StandardCharsets.US_ASCII));
            out.writeBytes("\r\n".getBytes(StandardCharsets.US_ASCII));
            out.write(body, i, n);
            out.writeBytes("\r\n".getBytes(StandardCharsets.US_ASCII));
        }
        out.writeBytes("0\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
        return out.toByteArray();
    }

    private static boolean hasHeader(String[] headers, String name) {
        for (String h : headers) {
            if (h.toLowerCase(Locale.ROOT).startsWith(name.toLowerCase(Locale.ROOT) + ":")) {
                return true;
            }
        }
        return false;
    }

    /** One request on a new connection. */
    static Response exchange(int port, byte[] request) throws IOException {
        String method = new String(request, 0, 8, StandardCharsets.ISO_8859_1).split(" ")[0];
        try (Conn conn = new Conn(port)) {
            conn.sendAsync(request);
            return conn.read(method);
        }
    }

    static Response get(int port, String path, String... headers) throws IOException {
        return exchange(port, request("GET", path, (byte[]) null, headers));
    }

    static Response post(int port, String path, String body, String... headers) throws IOException {
        return exchange(port, request("POST", path, body, headers));
    }

    static ControlApiApplication.Running start(Store store, Presence presence) {
        return start(store, presence, DEV_TOKENS, () -> store.ping(), Clock.systemUTC());
    }

    static ControlApiApplication.Running start(Store store, Presence presence, Wiring.Tokens tokens,
            Wiring.ReadyCheck ready, Clock clock) {
        return ControlApiApplication.start(new Wiring(store, presence, ready, tokens,
                ListenAddress.parse("127.0.0.1:0"), Duration.ofSeconds(30), clock));
    }

    static String json(String key, Response r) {
        String text = r.text();
        String needle = "\"" + key + "\":";
        int i = text.indexOf(needle);
        if (i < 0) {
            return null;
        }
        i += needle.length();
        if (text.charAt(i) == '"') {
            return text.substring(i + 1, text.indexOf('"', i + 1));
        }
        int end = i;
        while (end < text.length() && (Character.isDigit(text.charAt(end)) || text.charAt(end) == '-')) {
            end++;
        }
        return text.substring(i, end);
    }
}
