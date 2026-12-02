package dev.fleetrelay.controlapi;

import dev.fleetrelay.core.Store;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * Replays the request script of {@code decodehttpgen.go.txt} against a Java control-api and compares each status and
 * reply body with Go's, as bytes, after the same UUID replacement (see the generator's header for the rules). The
 * Go side is either the committed memory-mode golden or a live run of the generator against PostgreSQL.
 *
 * <p>The script holds every {@code rest-*} row of the core differential table ({@code encoding-gate.json}) twice,
 * {@code row-<name>} (the row's bytes) and {@code full-<name>} (the row's members after a complete request);
 * {@link #rowCoverageProblems} checks that against the table itself.
 */
final class DecodeReplay {

    /** The service clock of both sides. */
    static final Instant CLOCK = Instant.parse("2026-01-01T00:00:00Z");

    /**
     * Go keeps a {@code json.RawMessage} payload with ill-formed UTF-8 byte for byte and goes on (an otherwise valid
     * request is 201 in memory mode; in durable mode PostgreSQL refuses the stored bytes with 500, unless a later,
     * clean payload replaced them, which is 201); Java's RawJson cannot hold such bytes and refuses the request with
     * 400. The recorded, fail-closed {@code rest-raw-invalid-utf8} row: two hand-written steps and the
     * complete requests of the core table's three such rows ({@code RestDecodeDifferentialTest.RAW_ILL_FORMED_REST}).
     */
    static final Set<String> FAIL_CLOSED = Set.of("command-utf8-payload", "command-utf8-payload-key",
            "full-utf8-payload-string", "full-utf8-payload-key", "full-utf8-payload-repeated-clean-last");

    /** The core differential table, relative to the repository root (the generator's {@code coreTable}). */
    static final String CORE_TABLE = "java/fleetrelay-core/src/test/resources/go-fixtures/encoding-gate.json";

    private static final Pattern UUID = Pattern.compile(
            "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}");
    private static final HexFormat HEX = HexFormat.of();
    private static final byte[] INVALID = "{\"error\":\"invalid request\"}\n".getBytes(StandardCharsets.US_ASCII);

    private final int port;
    private final Store store;
    private final Map<String, String> uuids = new HashMap<>();
    private final List<String> created = new ArrayList<>();
    private String lease = "";
    private String leaseA = "";
    private String command = "";
    private String seq = "";
    final List<String> problems = new ArrayList<>();
    final List<String> failClosed = new ArrayList<>();
    int compared;

    DecodeReplay(int port, Store store) {
        this.port = port;
        this.store = store;
    }

    void run(JsonNode go) throws IOException {
        for (JsonNode s : go.get("steps")) {
            step(s);
        }
    }

    private void step(JsonNode s) throws IOException {
        String name = s.get("name").asString();
        if (s.get("kind").asString().equals("attempt")) {
            String id = s.hasNonNull("path") && s.get("path").asString().equals("@LAST@") ? last() : command;
            String error = null;
            try {
                store.createAttempt(id, "gw-h", 1, CLOCK, CLOCK.plusSeconds(3));
            } catch (RuntimeException e) {
                error = e.toString();
            }
            if ((error != null) != s.hasNonNull("storeError")) {
                problems.add(name + ": Java store error " + error + ", Go " + s.get("storeError"));
            }
            return;
        }
        String method = s.get("method").asString();
        String path = path(s.get("path").asString());
        String auth = switch (s.get("auth").asString()) {
            case "internal" -> ControlHttpContractTest.INT;
            case "operator" -> ControlHttpContractTest.OP;
            case "viewer" -> ControlHttpContractTest.VIEW;
            default -> throw new IllegalStateException(s.toString());
        };
        RawHttp.Response r = method.equals("GET")
                ? RawHttp.get(port, path, auth)
                : RawHttp.exchange(port, RawHttp.request(method, path, body(s), auth));
        if (name.equals("setup-lease")) {
            lease = RawHttp.json("lease_id", r);
        }
        if (name.equals("setup-lease-a")) {
            leaseA = RawHttp.json("lease_id", r);
        }
        if (method.equals("POST") && s.get("path").asString().equals("/v1/commands") && r.status() == 201) {
            String id = RawHttp.json("command_id", r);
            created.add(id);
            seq = RawHttp.json("device_sequence", r);
            if (name.equals("setup-command")) {
                command = id;
            }
        }
        byte[] reply = replace(r.body());
        if (FAIL_CLOSED.contains(name)) {
            if (r.status() == 400 && Arrays.equals(r.body(), INVALID)) {
                failClosed.add(name);
            } else {
                problems.add(name + ": Java must refuse with 400 invalid request, got " + r.status() + " "
                        + abbreviate(reply));
            }
            return;
        }
        compared++;
        int goStatus = s.get("status").asInt();
        if (r.status() != goStatus) {
            problems.add(name + ": status " + r.status() + ", Go " + goStatus + "; Java " + abbreviate(reply)
                    + " Go " + abbreviate(goReply(s)));
            return;
        }
        if (s.hasNonNull("replySha256")) {
            String sha = sha256(reply);
            if (reply.length != s.get("replyLength").asInt() || !sha.equals(s.get("replySha256").asString())) {
                problems.add(name + ": reply " + reply.length + " bytes sha " + sha + ", Go "
                        + s.get("replyLength").asInt() + " " + s.get("replySha256").asString() + "; Java starts "
                        + abbreviate(reply));
            }
            return;
        }
        byte[] want = goReply(s);
        if (!Arrays.equals(reply, want)) {
            problems.add(name + ":\n  want " + abbreviate(want) + "\n  got  " + abbreviate(reply));
        }
    }

    private static byte[] goReply(JsonNode s) {
        if (s.hasNonNull("replyHex")) {
            return HEX.parseHex(s.get("replyHex").asString());
        }
        if (s.hasNonNull("reply")) {
            return s.get("reply").asString().getBytes(StandardCharsets.UTF_8);
        }
        return new byte[0];
    }

    private String last() {
        return created.isEmpty() ? "missing-last" : created.get(created.size() - 1);
    }

    private String path(String p) {
        p = p.replace("@C@", command).replace("@LAST@", last());
        int i = p.indexOf("@CMD:");
        if (i >= 0) {
            int j = p.indexOf('@', i + 5);
            int n = Integer.parseInt(p.substring(i + 5, j));
            p = p.substring(0, i) + (n < created.size() ? created.get(n) : "missing-" + n) + p.substring(j + 1);
        }
        return p;
    }

    private byte[] body(JsonNode s) {
        byte[] b;
        if (s.hasNonNull("bodySpec")) {
            b = expand(s.get("bodySpec").asString(), lease);
        } else if (s.hasNonNull("bodyHex")) {
            b = HEX.parseHex(s.get("bodyHex").asString());
        } else {
            return null;
        }
        b = replaceAll(b, "@L@", lease);
        b = replaceAll(b, "@LA@", leaseA);
        b = replaceAll(b, "@C@", command);
        return replaceAll(b, "@SEQ@", seq);
    }

    private static byte[] replaceAll(byte[] in, String placeholder, String value) {
        String latin = new String(in, StandardCharsets.ISO_8859_1);
        return latin.replace(placeholder, value).getBytes(StandardCharsets.ISO_8859_1);
    }

    /** Each UUID, in order of first appearance over the whole run, becomes an ordinal UUID-shaped placeholder. */
    private byte[] replace(byte[] reply) {
        String latin = new String(reply, StandardCharsets.ISO_8859_1);
        Matcher m = UUID.matcher(latin);
        StringBuilder out = new StringBuilder(latin.length());
        while (m.find()) {
            String v = uuids.computeIfAbsent(m.group(), k -> String.format("00000000-0000-0000-0000-%012d",
                    uuids.size() + 1));
            m.appendReplacement(out, v);
        }
        m.appendTail(out);
        return out.toString().getBytes(StandardCharsets.ISO_8859_1);
    }

    /** {@code digits} in the generator: 1, 2, ..., 9, 1, 2, ... */
    static String digits(int n) {
        byte[] b = new byte[n];
        for (int i = 0; i < n; i++) {
            b[i] = (byte) ('1' + i % 9);
        }
        return new String(b, StandardCharsets.US_ASCII);
    }

    /** {@code commandWith} in the generator. */
    static String commandWith(String lease, String key, String payload) {
        return "{\"device_id\":\"dev-h\",\"lease_id\":\"" + lease + "\",\"idempotency_key\":\"" + key
                + "\",\"command_type\":\"PAUSE_TASK\",\"payload\":" + payload + ",\"expires_at\":\"2030-01-01T00:00:00Z\"}";
    }

    /** {@code expand} in the generator. */
    static byte[] expand(String spec, String lease) {
        if (spec.startsWith("core:")) {
            return coreExpand(spec.substring(5));
        }
        if (spec.startsWith("full:")) {
            String[] p = spec.substring(5).split(":", 3);
            return full(p[0], p[1], coreExpand(p[2]));
        }
        String[] parts = spec.split(":");
        int n = Integer.parseInt(parts[parts.length - 1]);
        String key = parts[1];
        String body = switch (parts[0]) {
            case "num" -> commandWith(lease, key, "{\"n\":" + switch (parts[2]) {
                case "int" -> digits(n);
                case "neg" -> "-" + digits(n);
                case "frac" -> "0." + digits(n);
                default -> throw new IllegalStateException(spec);
            } + "}");
            case "fit" -> commandWith(lease, key,
                    "{\"n\":" + digits(n - commandWith(lease, key, "{\"n\":}").length()) + "}");
            case "lt" -> commandWith(lease, key, "{\"s\":\"" + "<".repeat(n) + "\"}");
            default -> throw new IllegalStateException("unknown spec " + spec);
        };
        return body.getBytes(StandardCharsets.UTF_8);
    }

    /** {@code coreBody} in the generator ({@code commandBody} in {@code encodinggen.go.txt}). */
    static byte[] coreBody(String number) {
        return ("{\"device_id\":\"dev-1\",\"lease_id\":\"lease-1\",\"idempotency_key\":\"key-1\","
                + "\"command_type\":\"PAUSE_TASK\",\"payload\":{\"n\":" + number + "}}").getBytes(StandardCharsets.US_ASCII);
    }

    /** {@code coreExpand} in the generator ({@code expand} in {@code encodinggen.go.txt}). */
    static byte[] coreExpand(String spec) {
        String[] parts = spec.split(":");
        int n = Integer.parseInt(parts[parts.length - 1]);
        return switch (parts[0] + (parts.length == 3 ? ":" + parts[1] : "")) {
            case "cmd-number:int" -> coreBody(digits(n));
            case "cmd-number:neg" -> coreBody("-" + digits(n));
            case "cmd-number:frac" -> coreBody("0." + digits(n));
            case "cmd-fit" -> coreBody(digits(n - coreBody("").length));
            case "dispatch-number" -> ("{\"device_id\":\"dev-1\",\"gateway_id\":\"gw-1\",\"session_generation\":"
                    + digits(n) + "}").getBytes(StandardCharsets.US_ASCII);
            case "lease-number" -> ("{\"device_id\":\"dev-1\",\"ttl_seconds\":" + digits(n) + "}")
                    .getBytes(StandardCharsets.US_ASCII);
            case "unknown-number" -> ("{\"device_id\":\"dev-1\",\"zzz\":" + digits(n) + "}")
                    .getBytes(StandardCharsets.US_ASCII);
            default -> throw new IllegalStateException("unknown core spec " + spec);
        };
    }

    /** {@code base} in the generator. */
    static String base(String target, String key) {
        return switch (target) {
            case "session" -> "\"device\":{\"device_id\":\"dev-r\",\"display_name\":\"base-name\","
                    + "\"adapter_type\":\"base-adapter\",\"capabilities\":[\"base-cap\"],\"state\":\"base-state\"},"
                    + "\"gateway_id\":\"gw-r\"";
            case "lease" -> "\"device_id\":\"dev-l\",\"ttl_seconds\":300";
            case "command" -> "\"device_id\":\"dev-h\",\"lease_id\":\"@L@\",\"idempotency_key\":\"" + key
                    + "\",\"command_type\":\"PAUSE_TASK\",\"payload\":{\"base\":1},\"delivery_policy\":\"QUEUE_UNTIL\","
                    + "\"expires_at\":\"2030-01-01T00:00:00Z\"";
            case "dispatch" -> "\"device_id\":\"dev-a\",\"gateway_id\":\"gw-h\",\"session_generation\":1";
            case "ack" -> "\"device_id\":\"dev-a\",\"gateway_id\":\"gw-h\",\"session_generation\":1,\"lease_epoch\":1,"
                    + "\"device_sequence\":@SEQ@,\"result\":\"SUCCEEDED\",\"detail\":\"base\"";
            default -> throw new IllegalStateException("unknown target " + target);
        };
    }

    /** {@code identityPrefixes} in the generator. */
    private static final List<String> IDENTITY_PREFIXES = List.of(
            "{\"device_id\":\"dev-1\",\"lease_id\":\"lease-1\",\"idempotency_key\":\"key-1\",",
            "{\"device_id\":\"dev-1\",\"gateway_id\":\"gw-1\",",
            "{\"device_id\":\"dev-1\",");

    /** {@code full} in the generator: {@code "{" + base + ","} and the row's members. */
    static byte[] full(String target, String key, byte[] row) {
        if (row.length < 2 || row[0] != '{' || row[1] == '}') {
            throw new IllegalStateException("row is not an object with members");
        }
        int from = 1;
        for (String p : IDENTITY_PREFIXES) {
            byte[] prefix = p.getBytes(StandardCharsets.US_ASCII);
            if (row.length >= prefix.length && Arrays.equals(row, 0, prefix.length, prefix, 0, prefix.length)) {
                from = prefix.length;
                break;
            }
        }
        byte[] head = ("{" + base(target, key) + ",").getBytes(StandardCharsets.US_ASCII);
        byte[] out = Arrays.copyOf(head, head.length + row.length - from);
        System.arraycopy(row, from, out, head.length, row.length - from);
        return out;
    }

    /**
     * Every {@code rest-*} row of the core table must have its {@code row-} and {@code full-} step in the script, and
     * the script must have no such step for a row the table does not hold.
     */
    static List<String> rowCoverageProblems(JsonNode go) throws IOException {
        JsonNode table = JsonMapper.builder().build().readTree(Files.readAllBytes(repoRoot().resolve(CORE_TABLE)));
        Set<String> rows = new java.util.TreeSet<>();
        for (JsonNode row : table.get("rows")) {
            if (row.get("group").asString().startsWith("rest-")) {
                rows.add(row.get("name").asString());
            }
        }
        Set<String> verbatim = new java.util.TreeSet<>();
        Set<String> complete = new java.util.TreeSet<>();
        for (JsonNode s : go.get("steps")) {
            String name = s.get("name").asString();
            if (name.startsWith("row-")) {
                verbatim.add(name.substring(4));
            } else if (name.startsWith("full-")) {
                complete.add(name.substring(5));
            }
        }
        List<String> problems = new ArrayList<>();
        if (rows.size() < 90) {
            problems.add("only " + rows.size() + " rest rows in " + CORE_TABLE);
        }
        for (String r : rows) {
            if (!verbatim.contains(r)) {
                problems.add("no row-" + r + " step");
            }
            if (!complete.contains(r)) {
                problems.add("no full-" + r + " step");
            }
        }
        verbatim.removeAll(rows);
        complete.removeAll(rows);
        verbatim.forEach(r -> problems.add("row-" + r + " is not a row of the core table"));
        complete.forEach(r -> problems.add("full-" + r + " is not a row of the core table"));
        return problems;
    }

    static String sha256(byte[] b) {
        try {
            return HEX.formatHex(MessageDigest.getInstance("SHA-256").digest(b));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String abbreviate(byte[] b) {
        String s = new String(b, StandardCharsets.UTF_8);
        return s.length() <= 300 ? s : s.substring(0, 150) + "...(" + b.length + " bytes)";
    }

    /** The committed memory-mode golden. */
    static JsonNode memoryGolden() throws IOException {
        return JsonMapper.builder().build().readTree(
                Files.readAllBytes(ControlHttpContractTest.FIXTURES.resolve("decode-http.json")));
    }

    /**
     * Runs the generator against PostgreSQL at {@code dsn} (an empty schema with the migrations applied) and returns
     * its output. The generator is copied into a temporary package under the repository's {@code build/} (a
     * directory name starting with {@code _}, which {@code go build ./...} and {@code go vet ./...} skip) and removed
     * afterwards. It runs with {@code TZ=UTC}, the services' configuration. A missing Go toolchain, a non-zero exit or
     * a missing output fails the test; it never skips.
     */
    static JsonNode durableRun(String dsn) throws IOException, InterruptedException {
        Path root = repoRoot();
        Path work = Files.createTempDirectory(Files.createDirectories(root.resolve("build")), "_decodehttpgen-");
        Path out = Files.createTempDirectory("decodehttp-out-");
        try {
            Files.copy(ControlHttpContractTest.FIXTURES.resolve("decodehttpgen.go.txt"), work.resolve("main.go"));
            // The output goes to a file, not a pipe, so that the timeout below holds even if go run hangs.
            Path log = out.resolve("go-run.log");
            ProcessBuilder pb = new ProcessBuilder("go", "run", ".", "--pg", dsn, out.toString())
                    .directory(work.toFile()).redirectErrorStream(true).redirectOutput(log.toFile());
            // The services run with TZ=UTC (P2-3 AM4): pgx renders timestamptz in the process's local zone.
            pb.environment().put("TZ", "UTC");
            Process p;
            try {
                p = pb.start();
            } catch (IOException e) {
                throw new AssertionError("the Go toolchain is required for the durable decode differential", e);
            }
            if (!p.waitFor(10, TimeUnit.MINUTES)) {
                p.destroyForcibly().waitFor(30, TimeUnit.SECONDS);
                throw new AssertionError("go run of decodehttpgen timed out after 10 minutes: " + tail(log));
            }
            if (p.exitValue() != 0) {
                throw new AssertionError("go run of decodehttpgen exited " + p.exitValue() + ": " + tail(log));
            }
            Path result = out.resolve("decode-http.json");
            if (!Files.isRegularFile(result)) {
                throw new AssertionError("decodehttpgen wrote no decode-http.json: " + tail(log));
            }
            return JsonMapper.builder().build().readTree(Files.readAllBytes(result));
        } finally {
            deleteTree(work);
            deleteTree(out);
        }
    }

    private static String tail(Path log) throws IOException {
        String text = Files.isRegularFile(log) ? Files.readString(log, StandardCharsets.UTF_8) : "";
        return text.length() <= 8000 ? text : "..." + text.substring(text.length() - 8000);
    }

    static Path repoRoot() {
        Path p = Path.of("").toAbsolutePath();
        while (p != null && !Files.isRegularFile(p.resolve("go.mod"))) {
            p = p.getParent();
        }
        if (p == null) {
            throw new IllegalStateException("no go.mod above " + Path.of("").toAbsolutePath());
        }
        return p;
    }

    private static void deleteTree(Path dir) throws IOException {
        if (!Files.exists(dir)) {
            return;
        }
        try (var walk = Files.walk(dir)) {
            for (Path p : walk.sorted(java.util.Comparator.reverseOrder()).toList()) {
                Files.delete(p);
            }
        }
    }
}
