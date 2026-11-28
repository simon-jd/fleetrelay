package dev.fleetrelay.gateway.support;

import java.io.ByteArrayOutputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * Raw RFC 6455 client over a plain socket: exact handshake bytes, masked client frames with any opcode, FIN and RSV
 * bits, and a frame reader that reports RSV bits, partial frames, EOF and resets. No extension is ever negotiated.
 */
public final class RawWs implements AutoCloseable {

    public static final String KEY = "dGhlIHNhbXBsZSBub25jZQ==";
    private static final SecureRandom RANDOM = new SecureRandom();

    public final Socket socket;
    private final InputStream in;
    private final OutputStream out;
    private byte[] leftover = new byte[0];
    private int leftoverPos;

    private RawWs(Socket socket) throws IOException {
        this.socket = socket;
        // Buffered: a byte-at-a-time socket read made the client slow under host load (W3(d) pacing).
        this.in = new java.io.BufferedInputStream(socket.getInputStream(), 1 << 16);
        this.out = socket.getOutputStream();
    }

    /** Connect with an optional small receive buffer (0 keeps the default). */
    public static RawWs connect(int port, int receiveBuffer) throws IOException {
        Socket socket = new Socket();
        if (receiveBuffer > 0) {
            socket.setReceiveBufferSize(receiveBuffer);
        }
        socket.connect(new InetSocketAddress("127.0.0.1", port), 3000);
        socket.setTcpNoDelay(true);
        socket.setSoTimeout(10_000);
        return new RawWs(socket);
    }

    /** Connect and perform a plain handshake on {@code /ws}; fails unless the answer is 101. */
    public static RawWs open(int port) throws IOException {
        return open(port, 0);
    }

    public static RawWs open(int port, int receiveBuffer) throws IOException {
        RawWs ws = connect(port, receiveBuffer);
        Handshake hs = ws.handshake(standardRequest("127.0.0.1:" + port, null, List.of()));
        if (hs.status != 101) {
            ws.close();
            throw new IOException("handshake failed: " + hs.statusLine + " " + hs.bodyText());
        }
        return ws;
    }

    public static String standardRequest(String host, String origin, List<String> extraHeaders) {
        StringBuilder b = new StringBuilder();
        b.append("GET /ws HTTP/1.1\r\n");
        b.append("Host: ").append(host).append("\r\n");
        b.append("Upgrade: websocket\r\n");
        b.append("Connection: Upgrade\r\n");
        b.append("Sec-WebSocket-Key: ").append(KEY).append("\r\n");
        b.append("Sec-WebSocket-Version: 13\r\n");
        if (origin != null) {
            b.append("Origin: ").append(origin).append("\r\n");
        }
        for (String header : extraHeaders) {
            b.append(header).append("\r\n");
        }
        b.append("\r\n");
        return b.toString();
    }

    /** Parsed HTTP response head. Headers keep wire order; {@code body} is read to Content-Length for non-101. */
    public record Handshake(int status, String statusLine, List<String[]> headers, byte[] body, String rawHead) {

        public String header(String name) {
            for (String[] h : headers) {
                if (h[0].equalsIgnoreCase(name)) {
                    return h[1];
                }
            }
            return null;
        }

        public String bodyText() {
            return new String(body, StandardCharsets.UTF_8);
        }
    }

    public Handshake handshake(String request) throws IOException {
        return handshake(request.getBytes(StandardCharsets.ISO_8859_1));
    }

    public Handshake handshake(byte[] request) throws IOException {
        lastRequest = request;
        out.write(request);
        out.flush();
        ByteArrayOutputStream head = new ByteArrayOutputStream();
        int matched = 0;
        while (matched < 4) {
            int b = in.read();
            if (b < 0) {
                throw new EOFException("EOF in response head: " + head.toString(StandardCharsets.ISO_8859_1));
            }
            head.write(b);
            matched = (b == "\r\n\r\n".charAt(matched)) ? matched + 1 : (b == '\r' ? 1 : 0);
        }
        String text = head.toString(StandardCharsets.ISO_8859_1);
        String[] lines = text.substring(0, text.length() - 4).split("\r\n");
        String statusLine = lines[0];
        int status = Integer.parseInt(statusLine.split(" ")[1]);
        List<String[]> headers = new ArrayList<>();
        int length = -1;
        boolean chunked = false;
        for (int i = 1; i < lines.length; i++) {
            int colon = lines[i].indexOf(':');
            String name = lines[i].substring(0, colon);
            String value = lines[i].substring(colon + 1).trim();
            headers.add(new String[] {name, value});
            if (name.equalsIgnoreCase("Content-Length")) {
                length = Integer.parseInt(value);
            }
            if (name.equalsIgnoreCase("Transfer-Encoding") && value.toLowerCase(Locale.ROOT).contains("chunked")) {
                chunked = true;
            }
        }
        byte[] body = new byte[0];
        boolean head0 = new String(request(), StandardCharsets.ISO_8859_1).startsWith("HEAD ");
        if (status != 101 && !head0) {
            if (length >= 0) {
                body = in.readNBytes(length);
            } else if (chunked) {
                body = readChunked();
            }
        }
        return new Handshake(status, statusLine, headers, body, text);
    }

    private byte[] lastRequest = new byte[0];

    private byte[] request() {
        return lastRequest;
    }

    private byte[] readChunked() throws IOException {
        ByteArrayOutputStream body = new ByteArrayOutputStream();
        while (true) {
            String size = readLine();
            int n = Integer.parseInt(size.trim(), 16);
            if (n == 0) {
                readLine();
                return body.toByteArray();
            }
            body.write(in.readNBytes(n));
            readLine();
        }
    }

    private String readLine() throws IOException {
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        int b;
        while ((b = in.read()) >= 0 && b != '\n') {
            if (b != '\r') {
                line.write(b);
            }
        }
        return line.toString(StandardCharsets.ISO_8859_1);
    }

    // ------------------------------------------------------------------ frames

    public void sendFrame(int opcode, byte[] payload, boolean fin, int rsv) throws IOException {
        ByteArrayOutputStream frame = new ByteArrayOutputStream(payload.length + 14);
        frame.write((fin ? 0x80 : 0) | ((rsv & 7) << 4) | (opcode & 0x0F));
        int n = payload.length;
        if (n < 126) {
            frame.write(0x80 | n);
        } else if (n < 65536) {
            frame.write(0x80 | 126);
            frame.write(n >> 8);
            frame.write(n & 0xFF);
        } else {
            frame.write(0x80 | 127);
            for (int i = 7; i >= 0; i--) {
                frame.write((int) (((long) n >> (8 * i)) & 0xFF));
            }
        }
        byte[] mask = new byte[4];
        RANDOM.nextBytes(mask);
        frame.write(mask, 0, 4);
        byte[] masked = new byte[n];
        for (int i = 0; i < n; i++) {
            masked[i] = (byte) (payload[i] ^ mask[i & 3]);
        }
        frame.write(masked, 0, n);
        out.write(frame.toByteArray());
        out.flush();
    }

    public void sendText(String text) throws IOException {
        sendFrame(1, text.getBytes(StandardCharsets.UTF_8), true, 0);
    }

    public void sendText(byte[] utf8) throws IOException {
        sendFrame(1, utf8, true, 0);
    }

    public void sendBinary(byte[] payload) throws IOException {
        sendFrame(2, payload, true, 0);
    }

    public void sendClose(int code, String reason) throws IOException {
        byte[] r = reason.getBytes(StandardCharsets.UTF_8);
        byte[] p = new byte[2 + r.length];
        p[0] = (byte) (code >> 8);
        p[1] = (byte) code;
        System.arraycopy(r, 0, p, 2, r.length);
        sendFrame(8, p, true, 0);
    }

    /** One server frame. */
    public record Frame(boolean fin, int rsv, int opcode, byte[] payload) {
        public String text() {
            return new String(payload, StandardCharsets.UTF_8);
        }

        public int closeCode() {
            return payload.length >= 2 ? ((payload[0] & 0xFF) << 8) | (payload[1] & 0xFF) : 1005;
        }

        public String closeReason() {
            return payload.length > 2 ? new String(payload, 2, payload.length - 2, StandardCharsets.UTF_8) : "";
        }
    }

    /** End of a read: a frame, a clean EOF, a reset, or a timeout; {@code partial} counts bytes of a cut frame. */
    public record Read(Frame frame, boolean eof, boolean reset, boolean timeout, int partial, long declared) {
        /** Bytes of the cut frame's header plus payload that a complete frame would have had (0 if unknown). */
        public long fullLength() {
            return declared < 0 ? 0 : declared + (declared < 126 ? 2 : declared < 65536 ? 4 : 10);
        }
    }

    public Read read(int timeoutMs) throws IOException {
        socket.setSoTimeout(timeoutMs);
        ByteArrayOutputStream got = new ByteArrayOutputStream();
        long[] declared = {-1};
        try {
            int b0 = readByte(got);
            int b1 = readByte(got);
            long n = b1 & 0x7F;
            if (n == 126) {
                n = ((long) readByte(got) << 8) | readByte(got);
            } else if (n == 127) {
                n = 0;
                for (int i = 0; i < 8; i++) {
                    n = (n << 8) | readByte(got);
                }
            }
            declared[0] = n;
            byte[] payload = new byte[(int) n];
            for (int i = 0; i < n; i++) {
                payload[i] = (byte) readByte(got);
            }
            return new Read(new Frame((b0 & 0x80) != 0, (b0 >> 4) & 7, b0 & 0x0F, payload), false, false, false, 0,
                    n);
        } catch (EOFException eof) {
            return new Read(null, true, false, false, got.size(), declared[0]);
        } catch (SocketTimeoutException slow) {
            return new Read(null, false, false, true, got.size(), declared[0]);
        } catch (SocketException reset) {
            return new Read(null, false, true, false, got.size(), declared[0]);
        }
    }

    private int readByte(ByteArrayOutputStream got) throws IOException {
        if (leftoverPos < leftover.length) {
            int b = leftover[leftoverPos++] & 0xFF;
            got.write(b);
            return b;
        }
        int b = in.read();
        if (b < 0) {
            throw new EOFException();
        }
        got.write(b);
        return b;
    }

    /** Next complete message (fragments joined) or a terminal read; timeout in ms per frame. */
    public Message message(int timeoutMs) throws IOException {
        ByteArrayOutputStream data = new ByteArrayOutputStream();
        int opcode = -1;
        int rsv = 0;
        while (true) {
            Read r = read(timeoutMs);
            if (r.frame == null) {
                return new Message(-1, null, rsv, r);
            }
            Frame f = r.frame;
            rsv |= f.rsv;
            if (f.opcode == 8 || f.opcode == 9 || f.opcode == 10) {
                if (f.opcode == 8) {
                    return new Message(8, f.payload, rsv, r);
                }
                continue;
            }
            if (opcode < 0) {
                opcode = f.opcode;
            }
            data.write(f.payload, 0, f.payload.length);
            if (f.fin) {
                return new Message(opcode, data.toByteArray(), rsv, r);
            }
        }
    }

    /** {@code opcode} -1 means the read ended (see {@code end}). */
    public record Message(int opcode, byte[] payload, int rsv, Read end) {
        public String text() {
            return payload == null ? null : new String(payload, StandardCharsets.UTF_8);
        }

        public boolean isClose() {
            return opcode == 8;
        }

        public int closeCode() {
            return payload.length >= 2 ? ((payload[0] & 0xFF) << 8) | (payload[1] & 0xFF) : 1005;
        }

        public String closeReason() {
            return payload.length > 2 ? new String(payload, 2, payload.length - 2, StandardCharsets.UTF_8) : "";
        }
    }

    /** Abrupt close: RST instead of FIN. */
    public void reset() throws IOException {
        socket.setSoLinger(true, 0);
        socket.close();
    }

    @Override
    public void close() throws IOException {
        socket.close();
    }
}
