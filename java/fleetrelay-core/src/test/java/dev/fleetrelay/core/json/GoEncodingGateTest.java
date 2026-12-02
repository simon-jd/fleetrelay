package dev.fleetrelay.core.json;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import java.io.ByteArrayInputStream;
import java.io.DataInputStream;
import java.io.InputStream;
import java.io.StringReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import tools.jackson.core.JacksonException;
import tools.jackson.core.type.TypeReference;
import tools.jackson.databind.JavaType;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.annotation.JsonDeserialize;
import tools.jackson.databind.annotation.JsonSerialize;
import tools.jackson.databind.json.JsonMapper;

/**
 * P2-11 differential table: {@code encoding-gate.json}, produced by running Go's {@code encoding/json}
 * ({@code encodinggen.go.txt}; {@code java/scripts/check-go-goldens} regenerates it and fails on drift).
 *
 * <p>Each row is a byte sequence and a Go target type, decoded by {@code json.Unmarshal} (GoJson's mapper),
 * {@code Decoder.Decode} with {@code DisallowUnknownFields} (restReader) and the journal's capped double
 * {@code Decode} (strictReader). Every Java entry point of the matching reader must accept exactly when Go accepts,
 * and on success {@link GoJson#write} of the decoded value must equal Go's {@code json.Marshal}. Text entry points
 * ({@link String}, {@link java.io.Reader}) run only for rows whose bytes are well-formed UTF-8, the only bytes a Java
 * string can carry unchanged.
 *
 * <p>When both accept, the bytes are equal. One fail-closed boundary is asserted, not skipped: a
 * {@code json.RawMessage} keeps ill-formed UTF-8 as it is, so Go's {@code json.Marshal} output is not UTF-8
 * ({@code valueHex}); a Java string cannot hold those bytes, so {@link RawJson} refuses such a value. Exactly the rows
 * in {@link #RAW_ILL_FORMED} take that path, in every reader and entry point, and nothing else is allowed to differ
 * (P2-11 amendment B7).
 *
 * <p>Rows of the {@code rest-*} groups decode into control-api's request structs and are asserted by
 * {@link RestDecodeDifferentialTest}; this test skips them.
 */
class GoEncodingGateTest {

    private static final JsonMapper PLAIN = JsonMapper.builder().build();
    private static final HexFormat HEX = HexFormat.of();

    /** The rows E1 of the P2-11 contract names, by category. The table must keep all of them. */
    private static final List<String> REQUIRED_ROWS = List.of(
            "bom-object", "bom-array", "bom-string", "bom-number",
            "utf16le-object", "utf16be-object", "utf16le-bom-object", "utf16be-bom-object",
            "utf32le-object", "utf32be-object", "utf32le-bom-object", "utf32be-bom-object",
            "str-ff", "str-stray-continuation", "str-truncated-3", "key-ff-map",
            "outside-ff-before", "outside-ff-between", "outside-ff-after-object",
            "overlong-2-in-string", "overlong-3-in-string", "overlong-4-in-string", "overlong-nul-c080",
            "overlong-brace-outside",
            "esc-d800", "esc-dfff", "esc-key-map",
            "nul-in-string", "nul-before", "nul-between", "nul-after-object",
            "ws-leading", "ws-trailing", "ws-both-number");

    /** Rows where Go accepts a {@code json.RawMessage} holding ill-formed UTF-8 and Java refuses it (fail closed, B7). */
    static final Set<String> RAW_ILL_FORMED = Set.of("raw-invalid-string", "raw-invalid-object");

    private static JsonNode table;

    @TempDir
    Path tmp;

    @BeforeAll
    static void load() throws Exception {
        try (InputStream in = GoEncodingGateTest.class.getResourceAsStream("/go-fixtures/encoding-gate.json")) {
            assertThat(in).as("encoding-gate.json").isNotNull();
            table = PLAIN.readTree(in.readAllBytes());
        }
    }

    @Test
    void tableCoversTheContractRows() {
        Set<String> names = new TreeSet<>();
        for (JsonNode row : table.get("rows")) {
            names.add(row.get("name").asString());
        }
        assertThat(names).containsAll(REQUIRED_ROWS);
        assertThat(table.get("journalLimit").asInt()).isEqualTo(GoJson.JOURNAL_LIMIT);
        assertThat(table.get("singleBytes")).hasSize(256);
    }

    @Test
    void everyReaderAndEntryPointMatchesGo() throws Exception {
        List<String> problems = new ArrayList<>();
        int gateRejections = 0;
        int checks = 0;
        Set<String> rawRefused = new TreeSet<>();
        for (JsonNode row : table.get("rows")) {
            if (isRestRow(row)) {
                continue;
            }
            String name = row.get("name").asString();
            byte[] in = input(row);
            boolean textOk = wellFormed(in);
            String target = row.get("target").asString();
            JavaType type = javaType(target);
            boolean firstValueBad = firstValueBad(row);
            for (Mode mode : Mode.values()) {
                JsonNode go = row.get(mode.key);
                for (Entry entry : mode.entries(tmp)) {
                    if (entry.text() && !textOk) {
                        continue;
                    }
                    checks++;
                    String label = name + " " + mode.key + " " + entry.label();
                    Outcome got = run(entry, in, type);
                    if (firstValueBad && !(got.error() instanceof GoInput.Rejected)) {
                        problems.add(label + ": Go's first Decode fails (" + row.get("rest").get("error").asString()
                                + "); the gate must reject it, got " + got.error());
                    }
                    if (got.error() instanceof GoInput.Rejected rejected) {
                        gateRejections++;
                        if (!go.get("ok").asBoolean() && !rejected.getOriginalMessage().equals(go.get("error").asString())) {
                            problems.add(label + ": gate text " + rejected.getOriginalMessage() + " != Go "
                                    + go.get("error").asString());
                        }
                    }
                    if (go.get("ok").asBoolean() && go.hasNonNull("valueHex")) {
                        // Go's value is not UTF-8: only a RawMessage keeps such bytes. Java must refuse it.
                        if (got.error() instanceof JacksonException e
                                && String.valueOf(e.getMessage()).contains("json.RawMessage holds ill-formed UTF-8")) {
                            rawRefused.add(name);
                        } else {
                            problems.add(label + ": Go keeps ill-formed bytes in a RawMessage; Java must refuse, got "
                                    + (got.error() != null ? got.error() : abbreviate(got.written())));
                        }
                        continue;
                    }
                    compare(problems, label, go, got);
                }
            }
        }
        assertThat(problems).as("rows that differ from Go").isEmpty();
        assertThat(rawRefused).as("fail-closed RawMessage rows").isEqualTo(RAW_ILL_FORMED);
        assertThat(gateRejections).as("rows the gate itself rejected").isGreaterThan(100);
        assertThat(checks).isGreaterThan(1500);
    }

    /**
     * {@code readTree} has no typed target, so only Go's syntax verdict applies: where Go accepts, or fails for a
     * syntax, end-of-input or trailing-data reason, each reader's {@code readTree(byte[])} must agree.
     */
    @Test
    void readTreeFollowsGosSyntaxVerdict() {
        List<String> problems = new ArrayList<>();
        for (JsonNode row : table.get("rows")) {
            if (isRestRow(row)) {
                continue;
            }
            String name = row.get("name").asString();
            byte[] in = input(row);
            for (Mode mode : Mode.values()) {
                JsonNode go = row.get(mode.key);
                boolean goOk = go.get("ok").asBoolean();
                String kind = goOk ? "" : go.get("errorKind").asString();
                if (!goOk && !kind.equals("syntax") && !kind.equals("eof") && !kind.equals("trailing")) {
                    continue;
                }
                Throwable error = null;
                try {
                    switch (mode) {
                        case UNMARSHAL -> GoJson.mapper().readTree(in);
                        case REST -> GoJson.restReader().readTree(in);
                        case JOURNAL -> GoJson.strictReader().readTree(in);
                    }
                } catch (Throwable t) {
                    error = t;
                }
                if (goOk && error != null) {
                    problems.add(name + " " + mode.key + ": readTree rejects (" + error + "), Go accepts");
                } else if (!goOk && !(error instanceof JacksonException)) {
                    problems.add(name + " " + mode.key + ": readTree gives " + error + ", Go: " + go.get("error").asString());
                }
            }
        }
        assertThat(problems).isEmpty();
    }

    /** Go's {@code quoteChar} for every byte value, through the gate's own rejection text. */
    @Test
    void gateQuotesEveryByteLikeGo() {
        List<String> problems = new ArrayList<>();
        for (JsonNode single : table.get("singleBytes")) {
            int b = single.get("byte").asInt();
            String go = single.get("unmarshal").asString();
            byte[] doc = {(byte) b};
            String javaText;
            try {
                GoInput.firstValueEnd(doc, 0, 1, GoInput.Mode.UNMARSHAL);
                javaText = "";
            } catch (GoInput.Rejected e) {
                javaText = e.getOriginalMessage();
            }
            if (!go.equals(javaText)) {
                problems.add(b + ": Java [" + javaText + "] Go [" + go + "]");
            }
        }
        assertThat(problems).isEmpty();
    }

    private static void compare(List<String> problems, String label, JsonNode go, Outcome got) {
        boolean goOk = go.get("ok").asBoolean();
        if (!goOk) {
            if (got.error() == null) {
                problems.add(label + ": Java accepts (" + abbreviate(got.written()) + "), Go rejects: "
                        + go.get("error").asString());
            } else if (!(got.error() instanceof JacksonException)) {
                problems.add(label + ": rejects with a non-Jackson exception " + got.error());
            }
            return;
        }
        if (got.error() != null) {
            problems.add(label + ": Java rejects (" + got.error() + "), Go accepts " + abbreviate(expectedValue(go)));
            return;
        }
        String want = expectedValue(go);
        if (!want.equals(got.written())) {
            problems.add(label + ":\n  want " + abbreviate(want) + "\n  got  " + abbreviate(got.written()));
        }
    }

    /** Go's {@code json.Marshal} text of the decoded value (always UTF-8 outside the {@link #RAW_ILL_FORMED} rows). */
    private static String expectedValue(JsonNode go) {
        return go.get("value").asString();
    }

    /** A row of the {@code rest-*} groups (control-api request targets), asserted by RestDecodeDifferentialTest. */
    static boolean isRestRow(JsonNode row) {
        return row.get("group").asString().startsWith("rest-");
    }

    /** Go's single {@code Decode} fails with a syntax or end-of-input error: the first value itself is bad. */
    private static boolean firstValueBad(JsonNode row) {
        JsonNode rest = row.get("rest");
        if (rest.get("ok").asBoolean()) {
            return false;
        }
        String kind = rest.get("errorKind").asString();
        return kind.equals("syntax") || kind.equals("eof");
    }

    private static byte[] input(JsonNode row) {
        if (row.hasNonNull("inputHex")) {
            return HEX.parseHex(row.get("inputHex").asString());
        }
        if (!row.hasNonNull("spec")) {
            // omitempty drops an empty inputHex: the empty document.
            return new byte[0];
        }
        String spec = row.get("spec").asString();
        int limit = table.get("journalLimit").asInt();
        int colon = spec.indexOf(':');
        byte[] suffix = HEX.parseHex(spec.substring(colon + 1));
        boolean inside = spec.startsWith("inside-cap:");
        if (!inside && !spec.startsWith("after-cap:")) {
            throw new IllegalStateException("unknown spec " + spec);
        }
        // {} then spaces; the suffix ends exactly at the cap (inside) or starts right after it (after).
        int total = inside ? limit : limit + suffix.length;
        byte[] b = new byte[total];
        Arrays.fill(b, (byte) ' ');
        b[0] = '{';
        b[1] = '}';
        System.arraycopy(suffix, 0, b, total - suffix.length, suffix.length);
        return b;
    }

    private static JavaType javaType(String target) {
        var types = GoJson.mapper().getTypeFactory();
        return switch (target) {
            case "probe" -> types.constructType(EncodingProbe.class);
            case "strings" -> types.constructType(new TypeReference<List<String>>() {});
            case "string" -> types.constructType(String.class);
            case "int" -> types.constructType(Long.class);
            case "map" -> types.constructType(new TypeReference<Map<String, String>>() {});
            default -> throw new IllegalStateException("unknown target " + target);
        };
    }

    /** A Go zero value for a JSON {@code null} root, and Go's sorted map keys (unsigned UTF-8 byte order). */
    @SuppressWarnings("unchecked")
    static Object normalize(Object value, JavaType type) {
        Class<?> raw = type.getRawClass();
        if (value == null) {
            if (raw == EncodingProbe.class) {
                return new EncodingProbe("", 0, null, null, null);
            }
            if (raw == Long.class) {
                return 0L;
            }
            if (raw == String.class) {
                return "";
            }
            return null;
        }
        if (value instanceof EncodingProbe p) {
            return new EncodingProbe(p.s(), p.n(), p.l(), sorted(p.m()), p.raw());
        }
        if (value instanceof Map<?, ?> m) {
            return sorted((Map<String, String>) m);
        }
        return value;
    }

    private static Map<String, String> sorted(Map<String, String> m) {
        if (m == null) {
            return null;
        }
        Map<String, String> out = new TreeMap<>((a, b) -> Arrays.compareUnsigned(
                a.getBytes(StandardCharsets.UTF_8), b.getBytes(StandardCharsets.UTF_8)));
        out.putAll(m);
        return new LinkedHashMap<>(out);
    }

    private static String abbreviate(String s) {
        if (s == null) {
            return "null";
        }
        return s.length() <= 160 ? s : s.substring(0, 80) + "...(" + s.length() + ")";
    }

    /** One way of handing the row's bytes to a reader. */
    private record Entry(String label, boolean text, Read read) {
        Object read(byte[] in, JavaType type) throws Exception {
            return read.read(in, type);
        }
    }

    @FunctionalInterface
    private interface Read {
        Object read(byte[] in, JavaType type) throws Exception;
    }

    /** Either the reader's exception or GoJson.write of its (normalized) value. */
    private record Outcome(Throwable error, String written) {}

    private static Outcome run(Entry entry, byte[] in, JavaType type) {
        Object value;
        try {
            value = entry.read(in, type);
        } catch (Throwable t) {
            return new Outcome(t, null);
        }
        return new Outcome(null, GoJson.write(normalize(value, type)));
    }

    private static boolean wellFormed(byte[] b) {
        for (int i = 0; i < b.length; ) {
            int n = GoInput.runeSize(b, i, b.length);
            if (n == 0) {
                return false;
            }
            i += n;
        }
        return true;
    }

    private enum Mode {
        UNMARSHAL("unmarshal"),
        REST("rest"),
        JOURNAL("journal");

        final String key;

        Mode(String key) {
            this.key = key;
        }

        List<Entry> entries(Path tmp) {
            return switch (this) {
                case UNMARSHAL -> List.of(
                        new Entry("mapper.readValue(byte[])", false, (in, t) -> GoJson.mapper().readValue(in, t)),
                        new Entry("mapper.readValue(InputStream)", false,
                                (in, t) -> GoJson.mapper().readValue(new ByteArrayInputStream(in), t)),
                        new Entry("mapper.readerFor.readValue(DataInput)", false, (in, t) -> GoJson.mapper()
                                .readerFor(t).readValue((java.io.DataInput) new DataInputStream(new ByteArrayInputStream(in)))),
                        new Entry("GoJson.read(String)", true, (in, t) -> t.hasGenericTypes()
                                ? GoJson.mapper().readValue(utf8(in), t)
                                : GoJson.read(utf8(in), t.getRawClass())),
                        new Entry("mapper.readValue(Reader)", true,
                                (in, t) -> GoJson.mapper().readValue(new StringReader(utf8(in)), t)));
                case REST -> List.of(
                        new Entry("restReader.readValue(byte[])", false,
                                (in, t) -> GoJson.restReader().forType(t).readValue(in)),
                        new Entry("restReader.readValue(InputStream)", false,
                                (in, t) -> GoJson.restReader().forType(t).readValue(new ByteArrayInputStream(in))),
                        new Entry("restReader.readValue(String)", true,
                                (in, t) -> GoJson.restReader().forType(t).readValue(utf8(in))));
                case JOURNAL -> List.of(
                        new Entry("strictReader.readValue(byte[])", false,
                                (in, t) -> GoJson.strictReader().forType(t).readValue(in)),
                        new Entry("strictReader.readValue(InputStream)", false,
                                (in, t) -> GoJson.strictReader().forType(t).readValue(new ByteArrayInputStream(in))),
                        new Entry("strictReader.readValue(Path)", false, (in, t) -> {
                            Path file = Files.write(tmp.resolve("journal.json"), in);
                            return GoJson.strictReader().forType(t).readValue(file);
                        }),
                        new Entry("strictReader.readValue(Reader)", true,
                                (in, t) -> GoJson.strictReader().forType(t).readValue(new StringReader(utf8(in)))),
                        new Entry("strictReader.readValue(String)", true,
                                (in, t) -> GoJson.strictReader().forType(t).readValue(utf8(in))));
            };
        }
    }

    private static String utf8(byte[] in) {
        return new String(in, StandardCharsets.UTF_8);
    }

    /** Same field order, names and Go types as {@code probe} in {@code encodinggen.go.txt}. */
    @JsonPropertyOrder({"s", "n", "l", "m", "raw"})
    record EncodingProbe(
            @JsonProperty("s") String s,
            @JsonProperty("n") long n,
            @JsonProperty("l") List<String> l,
            @JsonProperty("m") Map<String, String> m,
            @JsonProperty("raw") @JsonSerialize(using = RawJson.Serializer.class)
                    @JsonDeserialize(using = RawJson.Deserializer.class) String raw) {

        EncodingProbe {
            s = s == null ? "" : s;
        }
    }
}
