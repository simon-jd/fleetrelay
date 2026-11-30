package dev.fleetrelay.it;

import dev.fleetrelay.core.json.GoTime;
import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.math.BigInteger;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicReference;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.core.StreamReadConstraints;
import tools.jackson.core.StreamReadFeature;
import tools.jackson.core.TokenStreamFactory;
import tools.jackson.core.json.JsonFactory;
import tools.jackson.core.ObjectReadContext;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.node.ObjectNode;

/**
 * The client side of {@code tests/integration/runtime_test.go}, kept as close to Go as the test needs.
 *
 * <ul>
 *   <li>{@link #request}: Go's {@code request} helper. GET without a body, POST with one; {@code Content-Type:
 *       application/json} and {@code Authorization: Bearer dev-operator-token} on both; a 2 s bound for the whole
 *       exchange ({@code http.Client{Timeout: 2 * time.Second}}); any status of 300 or more is an error carrying the
 *       path, the status and the body. HTTP/1.1, as Go's client speaks to an {@code http://} URL.</li>
 *   <li>{@link #decode}: {@code json.NewDecoder(resp.Body).Decode(&x)} into the Go struct the test declares
 *       ({@code control.Command}, {@code control.Lease}, or the {@code {Devices []control.Device}} envelope). The Go
 *       test fails when that decode fails, so a body Go would reject is an error here too: a top-level value that is
 *       neither an object nor {@code null}; a string field holding a non-string; a {@code uint64} field holding
 *       anything but an unsigned integer literal of at most 2^64-1 ({@code strconv.ParseUint}); a {@code time.Time}
 *       field holding anything but a JSON string that {@code time.Parse(time.RFC3339)} accepts, read from the raw
 *       bytes between the quotes as {@code Time.UnmarshalJSON} reads them; a {@code []string} or {@code []Device}
 *       field holding a non-array. {@code null} leaves a field at its zero value. Keys match a field exactly first,
 *       then by {@code encoding/json}'s fold ({@link #fold}); the
 *       last matching key wins; unknown keys and anything after the first value are ignored. The body is read as
 *       UTF-8 only (no BOM or UTF-16/32 detection), and an ill-formed byte becomes U+FFFD as in Go
 *       ({@link #goUtf8}).</li>
 *   <li>{@link #acquireBody} and {@link #commandBody}: {@code json.Marshal} of the test's request maps.</li>
 *   <li>{@link #goTimeJson}: {@code json.Marshal(time.Now().Add(20 * time.Second))} in the process's local zone,
 *       as the test's {@code expires_at}.</li>
 * </ul>
 *
 * <p>{@code GoWireTest} checks {@link #decode}, the request bodies and {@link #goTimeJson} against outputs of the Go code
 * ({@code go-fixtures/itgen.go.txt}).
 */
final class GoWire {

    static final String OPERATOR_TOKEN = "dev-operator-token";

    static final Duration CLIENT_TIMEOUT = Duration.ofSeconds(2);

    enum Kind { STRING, UINT64, TIME, RAW, STRING_LIST, DEVICE_LIST }

    /** A Go struct: JSON name to field kind, in Go declaration order. */
    record Shape(String name, Map<String, Kind> fields) {
    }

    /** {@code control.Device} (internal/control/model.go). */
    static final Shape DEVICE = shape("control.Device",
            "device_id", Kind.STRING, "display_name", Kind.STRING, "adapter_type", Kind.STRING,
            "capabilities", Kind.STRING_LIST, "last_seen_at", Kind.TIME, "state", Kind.STRING);

    /** {@code control.Lease}. */
    static final Shape LEASE = shape("control.Lease",
            "lease_id", Kind.STRING, "device_id", Kind.STRING, "operator_id", Kind.STRING,
            "lease_epoch", Kind.UINT64, "expires_at", Kind.TIME, "status", Kind.STRING);

    /** {@code control.Command}. */
    static final Shape COMMAND = shape("control.Command",
            "command_id", Kind.STRING, "idempotency_key", Kind.STRING, "operator_id", Kind.STRING,
            "device_id", Kind.STRING, "device_sequence", Kind.UINT64, "lease_id", Kind.STRING,
            "lease_epoch", Kind.UINT64, "command_type", Kind.STRING, "payload", Kind.RAW,
            "delivery_policy", Kind.STRING, "expires_at", Kind.TIME, "status", Kind.STRING,
            "result_detail", Kind.STRING, "created_at", Kind.TIME, "updated_at", Kind.TIME);

    /** The test's anonymous {@code struct { Devices []control.Device `json:"devices"` }}. */
    static final Shape DEVICES = shape("devices", "devices", Kind.DEVICE_LIST);

    private static final BigInteger MAX_UINT64 = BigInteger.ONE.shiftLeft(64).subtract(BigInteger.ONE);

    private static final JsonFactory JSON = JsonFactory.builder()
            .streamReadConstraints(StreamReadConstraints.builder()
                    .maxNestingDepth(10_000)
                    .maxNumberLength(Integer.MAX_VALUE)
                    .maxStringLength(Integer.MAX_VALUE)
                    .maxNameLength(Integer.MAX_VALUE)
                    .build())
            // Off, as in GoJson: the bytes are UTF-8 or nothing. With detection on, Jackson would strip a BOM and
            // read UTF-16/UTF-32 bodies that Go's scanner rejects.
            .disable(TokenStreamFactory.Feature.CHARSET_DETECTION)
            .disable(StreamReadFeature.AUTO_CLOSE_SOURCE)
            .build();

    private static final HttpClient HTTP = HttpClient.newBuilder()
            .version(HttpClient.Version.HTTP_1_1)
            .connectTimeout(CLIENT_TIMEOUT)
            // Go's client follows redirects (up to 10); the JDK's NORMAL policy follows them except https -> http,
            // up to jdk.httpclient.redirects.retrylimit (5). No endpoint the test calls redirects.
            .followRedirects(HttpClient.Redirect.NORMAL)
            .build();

    private GoWire() {
    }

    private static Shape shape(String name, Object... pairs) {
        Map<String, Kind> fields = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) {
            fields.put((String) pairs[i], (Kind) pairs[i + 1]);
        }
        return new Shape(name, Collections.unmodifiableMap(fields));
    }

    // ---- request ---------------------------------------------------------------------------------------------

    /** A failed {@code request}: transport error, timeout, or status of 300 or more. */
    static final class RequestException extends Exception {
        RequestException(String message, Throwable cause) {
            super(message, cause);
        }
    }

    enum Read { STATUS, JSON, ALL }

    record Reply(int statusCode, byte[] body) {}

    /** In Go the caller supplies a nil result for readiness and a struct for JSON endpoints. */
    static byte[] request(String base, String path, String jsonBody, Read read) throws RequestException {
        HttpRequest.Builder builder = HttpRequest.newBuilder(URI.create(base + path))
                .header("Content-Type", "application/json")
                .header("Authorization", "Bearer " + OPERATOR_TOKEN);
        if (jsonBody == null) {
            builder.GET();
        } else {
            builder.POST(HttpRequest.BodyPublishers.ofString(jsonBody, StandardCharsets.UTF_8));
        }
        Reply response = send(builder.build(), path, read);
        if (response.statusCode() >= 300) {
            throw new RequestException(path + ": " + response.statusCode() + " "
                    + new String(response.body(), StandardCharsets.UTF_8), null);
        }
        return response.body();
    }

    /** The Go metrics assertion calls io.ReadAll, with no extra request headers. */
    static Reply get(String url) throws RequestException {
        return send(HttpRequest.newBuilder(URI.create(url)).GET().build(), url, Read.ALL);
    }

    private record ErrorBody(int status, ByteArrayOutputStream received) {
        Reply reply() {
            return new Reply(status, received.toByteArray());
        }
    }

    private static Reply send(HttpRequest request, String what, Read read) throws RequestException {
        var errorBody = new AtomicReference<ErrorBody>();
        var exchange = new FutureTask<>(() -> {
            var response = HTTP.send(request, HttpResponse.BodyHandlers.ofInputStream());
            try (InputStream body = response.body()) {
                int status = response.statusCode();
                if (read != Read.ALL && status >= 300) {
                    var error = new ErrorBody(status, new ByteArrayOutputStream());
                    errorBody.set(error);
                    try {
                        body.transferTo(error.received());
                    } catch (IOException incomplete) {
                        // Go's request helper keeps the bytes returned alongside the read error.
                    }
                    return error.reply();
                }
                byte[] bytes = switch (read) {
                    case STATUS -> new byte[0];
                    case JSON -> firstJsonValue(body);
                    case ALL -> body.readAllBytes();
                };
                return new Reply(status, bytes);
            }
        });
        Thread.ofVirtual().start(exchange);
        try {
            return exchange.get(CLIENT_TIMEOUT.toMillis(), TimeUnit.MILLISECONDS);
        } catch (InterruptedException e) {
            exchange.cancel(true);
            Thread.currentThread().interrupt();
            throw new RequestException(what + ": interrupted", e);
        } catch (ExecutionException e) {
            throw new RequestException(what + ": " + e.getCause(), e.getCause());
        } catch (TimeoutException e) {
            exchange.cancel(true);
            ErrorBody error = errorBody.get();
            if (error != null) {
                return error.reply();
            }
            throw new RequestException(what + ": timeout after " + CLIENT_TIMEOUT, e);
        }
    }

    /** Locate one value without waiting for EOF. One framing character per byte preserves the original bytes
     * for decode(), including raw timestamp escapes and ill-formed UTF-8 inside strings. */
    static byte[] firstJsonValue(InputStream input) throws IOException {
        var buffered = new BufferedInputStream(input);
        buffered.mark(Integer.MAX_VALUE);
        var reader = new InputStreamReader(buffered, StandardCharsets.ISO_8859_1);
        try (var parser = JSON.createParser(ObjectReadContext.empty(), reader)) {
            JsonToken first = parser.nextToken();
            if (first == null) {
                return new byte[0];
            }
            parser.skipChildren();
            parser.finishToken();
            int length = Math.toIntExact(parser.currentLocation().getCharOffset());
            buffered.reset();
            return buffered.readNBytes(length);
        }
    }

    // ---- request bodies -------------------------------------------------------------------------------------

    private static final JsonMapper MAPPER = JsonMapper.builder().build();

    /** {@code json.Marshal(map[string]any{"device_id": deviceID})}. */
    static String acquireBody(String deviceId) {
        return MAPPER.writeValueAsString(MAPPER.createObjectNode().put("device_id", deviceId));
    }

    /**
     * {@code json.Marshal(payload)} of the Go test's command map: keys sorted, no spaces. Every value is ASCII
     * without {@code < > &}, so Go's HTML escaping changes no byte.
     */
    static String commandBody(String deviceId, String leaseId, String idempotencyKey, String expiresAt) {
        ObjectNode node = MAPPER.createObjectNode();
        node.put("command_type", "PAUSE_TASK");
        node.put("delivery_policy", "REQUIRE_ONLINE");
        node.put("device_id", deviceId);
        node.put("expires_at", expiresAt);
        node.put("idempotency_key", idempotencyKey);
        node.put("lease_id", leaseId);
        node.putObject("payload");
        return MAPPER.writeValueAsString(node);
    }

    // ---- expires_at ------------------------------------------------------------------------------------------

    /** {@code json.Marshal} of a {@code time.Time} at {@code instant} in {@code zone}, without the quotes. */
    static String goTimeJson(Instant instant, ZoneId zone) {
        int offset = zone.getRules().getOffset(instant).getTotalSeconds();
        return GoTime.format(new GoTime.Value(instant, offset));
    }

    // ---- decode ----------------------------------------------------------------------------------------------

    /** A decode Go would reject. */
    static final class DecodeException extends Exception {
        DecodeException(String message) {
            super(message);
        }
    }

    /**
     * A decoded Go struct: the last raw value seen for each field, or absent (the zero value). Strings are decoded
     * text; other kinds keep their token text.
     */
    static final class Decoded {
        private final Map<String, Object> values = new LinkedHashMap<>();
        private final Map<String, List<Decoded>> deviceStorage = new LinkedHashMap<>();

        /** The Go string field's value; {@code ""} for an absent key or {@code null}. */
        String string(String field) {
            Object v = values.get(field);
            return v instanceof String s ? s : "";
        }

        /** The {@code []control.Device} field; empty for an absent key or {@code null}. */
        @SuppressWarnings("unchecked")
        List<Decoded> list(String field) {
            Object v = values.get(field);
            return v instanceof List<?> l ? (List<Decoded>) l : List.of();
        }

        Map<String, Object> values() {
            return values;
        }
    }

    /** {@code json.NewDecoder(bytes).Decode(&v)} for a {@code v} of {@code shape}; see the class comment. */
    static Decoded decode(byte[] raw, Shape shape) throws DecodeException {
        byte[] body = goUtf8(raw);
        try (JsonParser p = JSON.createParser(ObjectReadContext.empty(), body)) {
            JsonToken t = p.nextToken();
            if (t == null) {
                throw new DecodeException("EOF");
            }
            Decoded out = new Decoded();
            if (t == JsonToken.VALUE_NULL) {
                return out;
            }
            if (t != JsonToken.START_OBJECT) {
                // Go still scans the whole value for syntax before it reports the type error.
                p.skipChildren();
                throw new DecodeException("json: cannot unmarshal " + goKind(t) + " into Go value of type "
                        + shape.name());
            }
            List<String> errors = new ArrayList<>();
            readObject(p, body, shape, out, errors);
            if (!errors.isEmpty()) {
                throw new DecodeException(errors.get(0));
            }
            return out;
        } catch (tools.jackson.core.JacksonException e) {
            throw new DecodeException("syntax: " + e.getOriginalMessage());
        } catch (RuntimeException e) {
            // Never escape an eventually loop: anything this reader cannot handle counts as a failed decode.
            throw new DecodeException("decode failed: " + e);
        }
    }

    /**
     * Go's handling of ill-formed UTF-8: {@code utf8.DecodeRune} returns {@code (RuneError, 1)} for every byte that
     * does not start a valid sequence (overlong forms, encoded surrogates, code points above U+10FFFF, truncated
     * sequences), and {@code encoding/json} writes U+FFFD for it inside a string. Outside a string the scanner
     * rejects both the byte and U+FFFD, so replacing every such byte with EF BF BD before parsing gives Go's verdict
     * and Go's decoded strings. Valid input is returned unchanged.
     */
    static byte[] goUtf8(byte[] in) {
        java.io.ByteArrayOutputStream out = null;
        int i = 0;
        while (i < in.length) {
            int n = validRuneLength(in, i);
            if (n > 0) {
                if (out != null) {
                    out.write(in, i, n);
                }
                i += n;
                continue;
            }
            if (out == null) {
                out = new java.io.ByteArrayOutputStream(in.length + 16);
                out.write(in, 0, i);
            }
            out.write(0xEF);
            out.write(0xBF);
            out.write(0xBD);
            i++;
        }
        return out == null ? in : out.toByteArray();
    }

    /** Length of the valid UTF-8 sequence at {@code i} by Go's {@code utf8.DecodeRune} rules, or 0. */
    private static int validRuneLength(byte[] b, int i) {
        int c0 = b[i] & 0xFF;
        if (c0 < 0x80) {
            return 1;
        }
        int lo = 0x80;
        int hi = 0xBF;
        int n;
        if (c0 >= 0xC2 && c0 <= 0xDF) {
            n = 2;
        } else if (c0 >= 0xE0 && c0 <= 0xEF) {
            n = 3;
            if (c0 == 0xE0) {
                lo = 0xA0;
            } else if (c0 == 0xED) {
                hi = 0x9F;
            }
        } else if (c0 >= 0xF0 && c0 <= 0xF4) {
            n = 4;
            if (c0 == 0xF0) {
                lo = 0x90;
            } else if (c0 == 0xF4) {
                hi = 0x8F;
            }
        } else {
            return 0;
        }
        if (i + n > b.length) {
            return 0;
        }
        int c1 = b[i + 1] & 0xFF;
        if (c1 < lo || c1 > hi) {
            return 0;
        }
        for (int k = 2; k < n; k++) {
            int ck = b[i + k] & 0xFF;
            if (ck < 0x80 || ck > 0xBF) {
                return 0;
            }
        }
        return n;
    }

    /** At START_OBJECT; returns at the matching END_OBJECT. Type errors are collected, as Go saves them. */
    private static void readObject(JsonParser p, byte[] body, Shape shape, Decoded out, List<String> errors) {
        while (p.nextToken() == JsonToken.PROPERTY_NAME) {
            String key = p.currentName();
            p.nextToken();
            String field = match(shape, key);
            if (field == null) {
                p.skipChildren();
                continue;
            }
            Kind kind = shape.fields().get(field);
            if (kind == Kind.DEVICE_LIST && p.currentToken() == JsonToken.START_ARRAY) {
                List<Decoded> storage = out.deviceStorage.computeIfAbsent(field, ignored -> new ArrayList<>());
                int length = 0;
                while (p.nextToken() != JsonToken.END_ARRAY) {
                    if (length == storage.size()) {
                        storage.add(new Decoded());
                    }
                    if (p.currentToken() == JsonToken.START_OBJECT) {
                        readObject(p, body, DEVICE, storage.get(length), errors);
                    } else if (p.currentToken() != JsonToken.VALUE_NULL) {
                        typeError(p, p.currentToken(), shape.name() + "." + field, "control.Device", errors);
                    }
                    length++;
                }
                if (length == 0) {
                    storage.clear();
                }
                out.values.put(field, List.copyOf(storage.subList(0, length)));
                continue;
            }
            if (kind == Kind.DEVICE_LIST && p.currentToken() == JsonToken.VALUE_NULL) {
                out.deviceStorage.remove(field);
            }
            Object value = readValue(p, body, kind, shape.name() + "." + field, errors);
            if (value != NO_CHANGE) {
                out.values.put(field, value);
            }
        }
    }

    private static final Object NO_CHANGE = new Object();

    private static Object readValue(JsonParser p, byte[] body, Kind kind, String where, List<String> errors) {
        JsonToken t = p.currentToken();
        if (t == JsonToken.VALUE_NULL) {
            // null is a no-op for strings, numbers and time.Time; slices become nil.
            return kind == Kind.STRING_LIST || kind == Kind.DEVICE_LIST ? null : NO_CHANGE;
        }
        switch (kind) {
            case STRING -> {
                if (t == JsonToken.VALUE_STRING) {
                    return p.getString();
                }
                return typeError(p, t, where, "string", errors);
            }
            case UINT64 -> {
                if (t == JsonToken.VALUE_NUMBER_INT) {
                    String text = p.getString();
                    if (!text.startsWith("-") && new BigInteger(text).compareTo(MAX_UINT64) <= 0) {
                        return text;
                    }
                    errors.add("json: cannot unmarshal number " + text + " into Go struct field " + where
                            + " of type uint64");
                    return NO_CHANGE;
                }
                if (t == JsonToken.VALUE_NUMBER_FLOAT) {
                    errors.add("json: cannot unmarshal number " + p.getString() + " into Go struct field " + where
                            + " of type uint64");
                    return NO_CHANGE;
                }
                return typeError(p, t, where, "uint64", errors);
            }
            case TIME -> {
                if (t != JsonToken.VALUE_STRING) {
                    p.skipChildren();
                    errors.add("Time.UnmarshalJSON: input is not a JSON string (" + where + ")");
                    return NO_CHANGE;
                }
                long start = p.currentTokenLocation().getByteOffset();
                p.getString(); // finishes the lazily read token, so the location is past the closing quote
                long end = p.currentLocation().getByteOffset();
                String raw = rawString(body, start, end);
                try {
                    GoTime.parse(raw);
                    return raw;
                } catch (RuntimeException e) {
                    errors.add("parsing time \"" + raw + "\" (" + where + "): " + e.getMessage());
                    return NO_CHANGE;
                }
            }
            case RAW -> {
                p.skipChildren();
                return "raw";
            }
            case STRING_LIST -> {
                if (t != JsonToken.START_ARRAY) {
                    return typeError(p, t, where, "[]string", errors);
                }
                List<String> items = new ArrayList<>();
                while (p.nextToken() != JsonToken.END_ARRAY) {
                    JsonToken e = p.currentToken();
                    if (e == JsonToken.VALUE_STRING) {
                        items.add(p.getString());
                    } else if (e == JsonToken.VALUE_NULL) {
                        items.add("");
                    } else {
                        typeError(p, e, where, "string", errors);
                    }
                }
                return items;
            }
            case DEVICE_LIST -> {
                return typeError(p, t, where, "[]control.Device", errors);
            }
            default -> throw new IllegalStateException(kind.toString());
        }
    }

    private static Object typeError(JsonParser p, JsonToken t, String where, String goType, List<String> errors) {
        p.skipChildren();
        errors.add("json: cannot unmarshal " + goKind(t) + " into Go struct field " + where + " of type " + goType);
        return NO_CHANGE;
    }

    /** The token's bytes, without the surrounding quotes, as {@code Time.UnmarshalJSON} receives them. */
    private static String rawString(byte[] body, long start, long end) {
        int from = (int) start;
        int to = (int) end;
        if (from < 0 || to > body.length || to - from < 2 || body[from] != '"' || body[to - 1] != '"') {
            throw new IllegalStateException("cannot locate the raw time string at " + start + ".." + end);
        }
        return new String(body, from + 1, to - from - 2, StandardCharsets.UTF_8);
    }

    private static String goKind(JsonToken t) {
        return switch (t) {
            case START_OBJECT -> "object";
            case START_ARRAY -> "array";
            case VALUE_STRING -> "string";
            case VALUE_NUMBER_INT, VALUE_NUMBER_FLOAT -> "number";
            case VALUE_TRUE, VALUE_FALSE -> "bool";
            default -> t.toString();
        };
    }

    /** {@code encoding/json} field lookup: exact name first, then the folded name. */
    static String match(Shape shape, String key) {
        if (shape.fields().containsKey(key)) {
            return key;
        }
        String folded = fold(key);
        for (String name : shape.fields().keySet()) {
            if (fold(name).equals(folded)) {
                return name;
            }
        }
        return null;
    }

    /**
     * {@code encoding/json.foldName} for matching against ASCII field names: ASCII a-z to upper case, U+017F (long s)
     * to {@code S}, U+212A (Kelvin sign) to {@code K}. Go folds a non-ASCII rune to the smallest rune of its
     * {@code unicode.SimpleFold} orbit; those two are the only non-ASCII runes whose orbit holds an ASCII letter, so
     * every other rune stays as it is and can never match an ASCII name (U+0131 dotless i folds to itself in Go).
     */
    static String fold(String name) {
        StringBuilder sb = new StringBuilder(name.length());
        name.codePoints().forEach(cp -> {
            if (cp >= 'a' && cp <= 'z') {
                sb.append((char) (cp - ('a' - 'A')));
            } else if (cp == 0x017F) {
                sb.append('S');
            } else if (cp == 0x212A) {
                sb.append('K');
            } else {
                sb.appendCodePoint(cp);
            }
        });
        return sb.toString();
    }

    static String utf8(byte[] bytes) {
        return new String(bytes, StandardCharsets.UTF_8);
    }
}
