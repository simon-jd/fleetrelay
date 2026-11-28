package dev.fleetrelay.gateway.ws;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/**
 * {@code json.NewDecoder(resp.Body).Decode(out)} up to the JSON text: read exactly the first JSON value from a
 * stream (bytes after it are left unread, as Go's Decoder returns once the value is complete), check it with Go's
 * scanner, and turn invalid UTF-8 inside strings into U+FFFD as Go's decoder does. A leading BOM is an error, as in
 * Go. Failures throw {@link Failure} whose message is Go's error text where it is short ({@code EOF},
 * {@code unexpected EOF}, {@code invalid character ...}).
 */
public final class GoBody {

    /** A body that Go's Decoder would reject. */
    public static final class Failure extends RuntimeException {
        Failure(String message) {
            super(message, null, false, false);
        }
    }

    private GoBody() {}

    /** The first JSON value of {@code input}, as valid UTF-8 text ready for {@code GoJson.read}. */
    public static String firstValue(InputStream input) throws IOException {
        byte[] value;
        try {
            value = readFirstValue(input instanceof BufferedInputStream ? input : new BufferedInputStream(input));
        } catch (IOException truncated) {
            // The body ended early (for example a dropped connection under an over-declared Content-Length):
            // net/http reports io.ErrUnexpectedEOF and Decode returns it.
            throw new Failure("unexpected EOF");
        }
        if (!GoScanner.checkValid(value)) {
            throw new Failure("invalid JSON value in response body");
        }
        return new String(GoUtf8.sanitize(value), StandardCharsets.UTF_8);
    }

    private static byte[] readFirstValue(InputStream in) throws IOException {
        int c = in.read();
        while (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
            c = in.read();
        }
        if (c < 0) {
            throw new Failure("EOF");
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream(256);
        if (c == '{' || c == '[') {
            int depth = 0;
            boolean inString = false;
            boolean escaped = false;
            while (true) {
                out.write(c);
                if (inString) {
                    if (escaped) {
                        escaped = false;
                    } else if (c == '\\') {
                        escaped = true;
                    } else if (c == '"') {
                        inString = false;
                    }
                } else if (c == '"') {
                    inString = true;
                } else if (c == '{' || c == '[') {
                    depth++;
                } else if (c == '}' || c == ']') {
                    depth--;
                    if (depth == 0) {
                        return out.toByteArray();
                    }
                }
                c = in.read();
                if (c < 0) {
                    throw new Failure("unexpected EOF");
                }
            }
        }
        if (c == '"') {
            boolean escaped = false;
            out.write(c);
            while (true) {
                c = in.read();
                if (c < 0) {
                    throw new Failure("unexpected EOF");
                }
                out.write(c);
                if (escaped) {
                    escaped = false;
                } else if (c == '\\') {
                    escaped = true;
                } else if (c == '"') {
                    return endOfScalar(in, out);
                }
            }
        }
        if (c == 't' || c == 'f' || c == 'n') {
            int length = c == 'f' ? 5 : 4;
            out.write(c);
            for (int i = 1; i < length; i++) {
                c = in.read();
                if (c < 0) {
                    throw new Failure("unexpected EOF");
                }
                out.write(c);
            }
            return endOfScalar(in, out);
        }
        if (c == '-' || (c >= '0' && c <= '9')) {
            out.write(c);
            while (true) {
                in.mark(1);
                int d = in.read();
                if (d >= '0' && d <= '9' || d == '.' || d == 'e' || d == 'E' || d == '+' || d == '-') {
                    out.write(d);
                } else {
                    if (d >= 0) {
                        in.reset();
                    }
                    return out.toByteArray();
                }
            }
        }
        throw new Failure("invalid character " + charQuote(c) + " looking for beginning of value");
    }

    /**
     * Go's Decoder ends a top-level string or literal only when the next byte or the end of the body arrives; the
     * byte is left unread. A body that breaks off here fails with {@code unexpected EOF}.
     */
    private static byte[] endOfScalar(InputStream in, ByteArrayOutputStream out) throws IOException {
        in.mark(1);
        if (in.read() >= 0) {
            in.reset();
        }
        return out.toByteArray();
    }

    /** encoding/json {@code quoteChar(c)}: {@code strconv.Quote(string(rune(c)))} in single quotes. */
    private static String charQuote(int c) {
        if (c == '\'') {
            return "'\\''";
        }
        if (c == '"') {
            return "'\"'";
        }
        String body;
        if (c == '\\') {
            body = "\\\\";
        } else if (GoText.isPrint(c)) {
            body = String.valueOf((char) c);
        } else if (c == 7) {
            body = "\\a";
        } else if (c == '\b') {
            body = "\\b";
        } else if (c == '\f') {
            body = "\\f";
        } else if (c == 11) {
            body = "\\v";
        } else if (c == '\n') {
            body = "\\n";
        } else if (c == '\t') {
            body = "\\t";
        } else if (c == '\r') {
            body = "\\r";
        } else if (c < 0x20 || c == 0x7f) {
            body = String.format("\\x%02x", c);
        } else {
            body = String.format("\\u%04x", c);
        }
        return "'" + body + "'";
    }
}
