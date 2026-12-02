package dev.fleetrelay.core.json;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import com.fasterxml.jackson.annotation.JsonSetter;
import com.fasterxml.jackson.annotation.Nulls;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Modifier;
import java.lang.reflect.ParameterizedType;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import tools.jackson.core.JacksonException;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.core.exc.StreamConstraintsException;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectReader;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.annotation.JsonDeserialize;
import tools.jackson.databind.annotation.JsonSerialize;
import tools.jackson.databind.json.JsonMapper;

/**
 * P3-4 differential table: the {@code rest-*} groups of {@code encoding-gate.json}, decoded by Go's
 * {@code encoding/json} into copies of the request structs of {@code internal/controlhttp/server.go}
 * ({@code encodinggen.go.txt}; {@code java/scripts/check-go-goldens} regenerates the file and fails on drift).
 *
 * <p>For every row the REST reader (every byte and text entry point) must accept exactly when Go's
 * {@code Decoder} with {@code DisallowUnknownFields} accepts, and {@link GoJson#write} of the decoded value must equal
 * Go's {@code json.Marshal} (its SHA-256 and length when longer than 4 KiB). The mapper must match Go's
 * {@code json.Unmarshal} on the fold, number and UTF-8 groups; on the repeat and coercion groups it differs from Go
 * exactly on {@link #MAPPER_RECORDED} (it replaces a repeated struct key and keeps Jackson's list semantics). The
 * journal reader must match Go's journal decode on the fold group. Two fail-closed sets are asserted, not skipped:
 * {@link #RAW_ILL_FORMED_REST} (a {@code json.RawMessage} payload with ill-formed UTF-8, which {@link RawJson}
 * refuses) and {@link #BEYOND_BODY_CAP} (a number longer than {@link GoJson#MAX_NUMBER_LENGTH}, which no request
 * body under control-api's 1 MiB cap can hold).
 *
 * <p>Also: Go's per-rune fold table against {@link GoNames#foldRune} over every code point; a forked JVM under a
 * Turkish default locale decodes the fold rows the same way; the request mirrors have ASCII, fold-distinct names and
 * only the field types the REST merge rules cover.
 */
class RestDecodeDifferentialTest {

    private static final JsonMapper PLAIN = JsonMapper.builder().build();
    private static final HexFormat HEX = HexFormat.of();

    /** Go keeps the ill-formed payload bytes (or the last, clean payload); RawJson refuses (P2-11 B7, B8, V2-2). */
    static final Set<String> RAW_ILL_FORMED_REST =
            Set.of("utf8-payload-string", "utf8-payload-key", "utf8-payload-repeated-clean-last");

    /** Longer than {@link GoJson#MAX_NUMBER_LENGTH}: over control-api's body cap, so no request can carry it. */
    static final Set<String> BEYOND_BODY_CAP = Set.of("number-int-1048577");

    /**
     * The mapper ({@code json.Unmarshal} for the gateway, store and presence) replaces a repeated struct key and keeps
     * Jackson's list semantics ({@code null} element kept as {@code null}, a repeated list replaced). Only a foreign
     * writer produces these inputs; recorded as {@code mapper-repeated-object-keys} and the mapper part of
     * {@code type-binding-coercion}.
     */
    static final Set<String> MAPPER_RECORDED = Set.of(
            "repeat-device-merge", "repeat-device-through-fold",
            "repeat-caps-null-element", "repeat-caps-three", "repeat-caps-empty-clears", "repeat-caps-null-clears",
            "repeat-caps-same-object", "repeat-caps-grow", "repeat-null-every-field-session",
            "coerce-null-element", "coerce-null-after-value");

    private static JsonNode table;

    @BeforeAll
    static void load() throws IOException {
        table = loadTable();
    }

    static JsonNode loadTable() throws IOException {
        try (InputStream in = RestDecodeDifferentialTest.class.getResourceAsStream("/go-fixtures/encoding-gate.json")) {
            assertThat(in).as("encoding-gate.json").isNotNull();
            return PLAIN.readTree(in.readAllBytes());
        }
    }

    @Test
    void tableHoldsTheContractRows() {
        Set<String> groups = new TreeSet<>();
        Set<String> names = new TreeSet<>();
        for (JsonNode row : restRows(table)) {
            groups.add(row.get("group").asString());
            names.add(row.get("name").asString());
        }
        assertThat(groups).containsExactly("rest-coercion", "rest-fold", "rest-number", "rest-repeat", "rest-utf8");
        assertThat(names).contains(
                "fold-long-s-session", "fold-kelvin-command", "fold-dotted-capital-i-unknown", "fold-dotless-i-unknown",
                "repeat-string", "repeat-device-merge", "repeat-device-string",
                "utf8-device-id-ff", "utf8-struct-key", "utf8-payload-string",
                "number-int-10000", "number-int-10001", "number-int-131072", "number-int-131073",
                "number-int-1000000", "number-fit-1048576", "number-int-1048577",
                "coerce-nested-array", "coerce-null-element");
        assertThat(names).containsAll(RAW_ILL_FORMED_REST).containsAll(BEYOND_BODY_CAP).containsAll(MAPPER_RECORDED);
    }

    @Test
    void restReaderMatchesGoOnEveryRow() {
        List<String> problems = new ArrayList<>();
        Set<String> rawRefused = new TreeSet<>();
        Set<String> capRefused = new TreeSet<>();
        int checks = 0;
        for (JsonNode row : restRows(table)) {
            String name = row.get("name").asString();
            byte[] in = input(row);
            Class<?> type = target(row.get("target").asString());
            JsonNode go = row.get("rest");
            for (Entry e : restEntries()) {
                if (e.text() && !wellFormed(in)) {
                    continue;
                }
                checks++;
                Outcome got = run(e, in, type);
                String label = name + " " + e.label();
                if (RAW_ILL_FORMED_REST.contains(name)) {
                    if (rawRefusal(got)) {
                        rawRefused.add(name);
                    } else {
                        problems.add(label + ": Java must refuse a RawMessage with ill-formed UTF-8, got " + got);
                    }
                    continue;
                }
                if (BEYOND_BODY_CAP.contains(name)) {
                    if (got.error() instanceof StreamConstraintsException) {
                        capRefused.add(name);
                    } else {
                        problems.add(label + ": Java must refuse a number beyond the body cap, got " + got);
                    }
                    continue;
                }
                compare(problems, label, go, got);
            }
        }
        assertThat(problems).as("REST rows that differ from Go").isEmpty();
        assertThat(rawRefused).isEqualTo(RAW_ILL_FORMED_REST);
        assertThat(capRefused).isEqualTo(BEYOND_BODY_CAP);
        assertThat(checks).isGreaterThan(200);
    }

    @Test
    void mapperMatchesGoOutsideTheRecordedRows() {
        List<String> problems = new ArrayList<>();
        Set<String> recorded = new TreeSet<>();
        for (JsonNode row : restRows(table)) {
            String name = row.get("name").asString();
            String group = row.get("group").asString();
            byte[] in = input(row);
            Class<?> type = target(row.get("target").asString());
            JsonNode go = row.get("unmarshal");
            for (Entry e : mapperEntries()) {
                if (e.text() && !wellFormed(in)) {
                    continue;
                }
                Outcome got = run(e, in, type);
                String label = name + " " + e.label();
                if (RAW_ILL_FORMED_REST.contains(name)) {
                    if (!rawRefusal(got)) {
                        problems.add(label + ": must refuse, got " + got);
                    }
                    continue;
                }
                if (BEYOND_BODY_CAP.contains(name)) {
                    if (!(got.error() instanceof StreamConstraintsException)) {
                        problems.add(label + ": must refuse, got " + got);
                    }
                    continue;
                }
                List<String> rowProblems = new ArrayList<>();
                compare(rowProblems, label, go, got);
                if (rowProblems.isEmpty()) {
                    continue;
                }
                if (group.equals("rest-repeat") || group.equals("rest-coercion")) {
                    recorded.add(name);
                } else {
                    problems.addAll(rowProblems);
                }
            }
        }
        assertThat(problems).as("mapper rows that differ from Go").isEmpty();
        assertThat(recorded).as("recorded mapper differences").isEqualTo(new TreeSet<>(MAPPER_RECORDED));
    }

    @Test
    void journalReaderMatchesGoOnTheFoldRows() {
        List<String> problems = foldRowProblems(table);
        assertThat(problems).isEmpty();
    }

    /** The fold rows on all three readers; also run by {@link LocaleProbe} in a JVM whose default locale is tr-TR. */
    static List<String> foldRowProblems(JsonNode table) {
        List<String> problems = new ArrayList<>();
        int checks = 0;
        for (JsonNode row : restRows(table)) {
            if (!row.get("group").asString().equals("rest-fold")) {
                continue;
            }
            String name = row.get("name").asString();
            byte[] in = input(row);
            Class<?> type = target(row.get("target").asString());
            for (Entry e : restEntries()) {
                checks += checkEntry(problems, name, e, in, type, row.get("rest"));
            }
            for (Entry e : mapperEntries()) {
                checks += checkEntry(problems, name, e, in, type, row.get("unmarshal"));
            }
            for (Entry e : journalEntries()) {
                checks += checkEntry(problems, name, e, in, type, row.get("journal"));
            }
        }
        if (checks < 100) {
            problems.add("only " + checks + " fold checks ran");
        }
        return problems;
    }

    private static int checkEntry(List<String> problems, String name, Entry e, byte[] in, Class<?> type, JsonNode go) {
        if (e.text() && !wellFormed(in)) {
            return 0;
        }
        compare(problems, name + " " + e.label(), go, run(e, in, type));
        return 1;
    }

    /** Go's decoder matches exactly these runes to a one-letter ASCII field; Java's fold must agree everywhere. */
    @Test
    void foldTableMatchesGoForEveryCodePoint() {
        Map<Integer, Integer> go = new HashMap<>();
        for (JsonNode pair : table.get("foldTable")) {
            go.put(pair.get(0).asInt(), pair.get(1).asInt());
        }
        assertThat(go).containsEntry(0x017F, (int) 'S').containsEntry(0x212A, (int) 'K').hasSize(54);
        List<String> problems = new ArrayList<>();
        for (int cp = 0; cp <= 0x10FFFF; cp++) {
            if (cp >= 0xD800 && cp <= 0xDFFF) {
                continue;
            }
            int f = GoNames.foldRune(cp);
            boolean letter = f >= 'A' && f <= 'Z';
            Integer want = go.get(cp);
            if (letter && (want == null || want != f)) {
                problems.add(String.format("U+%04X: Java folds to %c, Go %s", cp, f, want));
            } else if (!letter && want != null) {
                problems.add(String.format("U+%04X: Go folds to %c, Java does not", cp, want));
            }
        }
        assertThat(problems).isEmpty();
    }

    /**
     * The static mappers are built when GoJson loads, under the JVM's default locale. A child JVM started with
     * {@code -Duser.language=tr -Duser.country=TR} runs the fold rows on all three readers: Jackson's
     * case-insensitive matching would lower-case {@code I} to a dotless i there.
     */
    @Test
    void foldRowsMatchGoUnderATurkishDefaultLocale() throws Exception {
        String cp = System.getProperty("surefire.test.class.path");
        if (cp == null || cp.isBlank()) {
            cp = System.getProperty("java.class.path");
        }
        Path java = Path.of(System.getProperty("java.home"), "bin", "java");
        // The child's output goes to a file, not a pipe, so that the timeout holds even if the child hangs.
        Path log = Files.createTempFile("p34-locale-probe-", ".log");
        try {
            ProcessBuilder pb = new ProcessBuilder(java.toString(), "-Duser.language=tr", "-Duser.country=TR",
                    "-cp", cp, LocaleProbe.class.getName());
            pb.redirectErrorStream(true).redirectOutput(log.toFile());
            Process p = pb.start();
            if (!p.waitFor(120, TimeUnit.SECONDS)) {
                p.destroyForcibly().waitFor(30, TimeUnit.SECONDS);
                throw new AssertionError("the tr-TR child JVM did not finish in 120 s: "
                        + Files.readString(log, StandardCharsets.UTF_8));
            }
            String text = Files.readString(log, StandardCharsets.UTF_8);
            assertThat(p.exitValue()).as(text).isZero();
            assertThat(text).contains("locale tr_TR").contains("problems 0");
        } finally {
            Files.deleteIfExists(log);
        }
    }

    /** Main of the child JVM in {@link #foldRowsMatchGoUnderATurkishDefaultLocale}. */
    public static final class LocaleProbe {
        public static void main(String[] args) throws IOException {
            System.out.println("locale " + Locale.getDefault());
            List<String> problems = foldRowProblems(loadTable());
            problems.forEach(System.out::println);
            System.out.println("problems " + problems.size());
            System.exit(problems.isEmpty() && Locale.getDefault().toString().equals("tr_TR") ? 0 : 1);
        }
    }

    /** {@link GoNames.Names} relies on ASCII, fold-distinct names; the REST merge rules cover only these field types. */
    @Test
    void mirrorsHaveAsciiFoldDistinctNamesAndMergeableTypes() {
        List<String> problems = new ArrayList<>();
        for (Class<?> type : List.of(SessionReq.class, DeviceReq.class, LeaseReq.class, CommandReq.class,
                DispatchReq.class, AckReq.class)) {
            problems.addAll(requestTypeProblems(type));
        }
        assertThat(problems).isEmpty();
    }

    /**
     * The mirrors declare, field by field and in order, what {@code rest-request-fields.txt} lists: JSON name, Java
     * type, null handling, deserializer and initial value. control-api's {@code RoutesTest} checks its
     * {@code Requests} against the same file, so the rows this test decodes stand for the types control-api binds.
     */
    @Test
    void mirrorsMatchTheRequestFieldTable() throws IOException {
        Map<Class<?>, String> structs = new java.util.LinkedHashMap<>();
        structs.put(DeviceReq.class, "device");
        structs.put(SessionReq.class, "session");
        structs.put(LeaseReq.class, "lease");
        structs.put(CommandReq.class, "command");
        structs.put(DispatchReq.class, "dispatch");
        structs.put(AckReq.class, "ack");
        List<String> declared = new ArrayList<>();
        for (Class<?> type : structs.keySet()) {
            declared.addAll(describeFields(type, structs));
        }
        try (InputStream in = RestDecodeDifferentialTest.class.getResourceAsStream("/rest-request-fields.txt")) {
            assertThat(in).as("rest-request-fields.txt").isNotNull();
            assertThat(declared).containsExactlyElementsOf(fieldTable(new String(in.readAllBytes(), StandardCharsets.UTF_8)));
        }
    }

    /** The table's lines without comments, columns joined by one space. */
    static List<String> fieldTable(String text) {
        List<String> out = new ArrayList<>();
        for (String line : text.split("\n")) {
            String t = line.strip();
            if (!t.isEmpty() && !t.startsWith("#")) {
                out.add(String.join(" ", t.split("\\s+")));
            }
        }
        return out;
    }

    /** One table line per {@code @JsonProperty} field of {@code type}, in declaration order. */
    static List<String> describeFields(Class<?> type, Map<Class<?>, String> structs) {
        Object fresh;
        try {
            var c = type.getDeclaredConstructor();
            c.setAccessible(true);
            fresh = c.newInstance();
        } catch (ReflectiveOperationException e) {
            throw new IllegalStateException(e);
        }
        List<String> out = new ArrayList<>();
        for (Field f : type.getDeclaredFields()) {
            JsonProperty p = f.getAnnotation(JsonProperty.class);
            if (p == null || Modifier.isStatic(f.getModifiers())) {
                continue;
            }
            String javaType = structs.containsKey(f.getType()) ? structs.get(f.getType())
                    : f.getGenericType().getTypeName().replace("java.lang.", "").replace("java.util.", "")
                            .replace("dev.fleetrelay.core.json.GoTime$Value", "GoTime.Value");
            JsonSetter setter = f.getAnnotation(JsonSetter.class);
            String nulls = setter == null || setter.nulls() == Nulls.DEFAULT ? "SET" : setter.nulls().name();
            JsonDeserialize d = f.getAnnotation(JsonDeserialize.class);
            String deserializer = d == null || d.using() == ValueDeserializer.None.class ? "-"
                    : d.using().getEnclosingClass() == RawJson.class ? "RawJson." + d.using().getSimpleName()
                    : d.using().getSimpleName();
            Object v;
            try {
                f.setAccessible(true);
                v = f.get(fresh);
            } catch (IllegalAccessException e) {
                throw new IllegalStateException(e);
            }
            String initial = v == null ? "null" : v instanceof String str ? "\"" + str + "\""
                    : GoTime.ZERO.equals(v) ? "GoTime.ZERO" : structs.containsKey(v.getClass()) ? "new" : String.valueOf(v);
            out.add(String.join(" ", structs.get(type), p.value(), javaType, nulls, deserializer, initial));
        }
        return out;
    }

    /**
     * Problems with a REST request type: a non-ASCII or fold-equal property name, or a field whose type the REST
     * merge rules do not cover (a record or map would be replaced or merged differently from Go). Used for these
     * mirrors; control-api's {@code RoutesTest} has its own copy of the name check for {@code Requests}, and both type
     * sets are pinned to {@code rest-request-fields.txt}.
     */
    public static List<String> requestTypeProblems(Class<?> type) {
        List<String> problems = new ArrayList<>();
        Map<String, String> byFold = new TreeMap<>();
        for (Field f : type.getDeclaredFields()) {
            JsonProperty p = f.getAnnotation(JsonProperty.class);
            if (p == null || Modifier.isStatic(f.getModifiers())) {
                continue;
            }
            String name = p.value();
            if (!GoNames.isAscii(name)) {
                problems.add(type.getSimpleName() + "." + name + " is not ASCII");
            }
            String prev = byFold.put(GoNames.fold(name), name);
            if (prev != null) {
                problems.add(type.getSimpleName() + ": " + prev + " and " + name + " fold alike");
            }
            Class<?> t = f.getType();
            boolean ok = t == String.class || t == long.class || t == Long.class || t == GoTime.Value.class
                    || (t == List.class && f.getGenericType() instanceof ParameterizedType pt
                            && pt.getActualTypeArguments()[0] == String.class)
                    || (!t.isRecord() && !Map.class.isAssignableFrom(t) && !t.isInterface() && !t.isArray()
                            && !t.isPrimitive() && t.getName().startsWith(type.getPackageName()));
            if (!ok) {
                problems.add(type.getSimpleName() + "." + name + " has type " + f.getGenericType()
                        + ", which the REST merge rules do not cover");
            }
        }
        return problems;
    }

    // ---- shared helpers ------------------------------------------------------------------------------------------

    static List<JsonNode> restRows(JsonNode table) {
        List<JsonNode> out = new ArrayList<>();
        for (JsonNode row : table.get("rows")) {
            if (GoEncodingGateTest.isRestRow(row)) {
                out.add(row);
            }
        }
        return out;
    }

    static byte[] input(JsonNode row) {
        if (row.hasNonNull("inputHex")) {
            return HEX.parseHex(row.get("inputHex").asString());
        }
        return expand(row.get("spec").asString());
    }

    /** {@code digits} in {@code encodinggen.go.txt}: 1, 2, ..., 9, 1, 2, ... */
    static String digits(int n) {
        byte[] b = new byte[n];
        for (int i = 0; i < n; i++) {
            b[i] = (byte) ('1' + i % 9);
        }
        return new String(b, StandardCharsets.US_ASCII);
    }

    /** {@code commandBody} in {@code encodinggen.go.txt}. */
    static byte[] commandBody(String number) {
        return ("{\"device_id\":\"dev-1\",\"lease_id\":\"lease-1\",\"idempotency_key\":\"key-1\","
                + "\"command_type\":\"PAUSE_TASK\",\"payload\":{\"n\":" + number + "}}")
                .getBytes(StandardCharsets.US_ASCII);
    }

    /** {@code expand} in {@code encodinggen.go.txt}. */
    static byte[] expand(String spec) {
        String[] parts = spec.split(":");
        int n = Integer.parseInt(parts[parts.length - 1]);
        return switch (parts[0] + (parts.length == 3 ? ":" + parts[1] : "")) {
            case "cmd-number:int" -> commandBody(digits(n));
            case "cmd-number:neg" -> commandBody("-" + digits(n));
            case "cmd-number:frac" -> commandBody("0." + digits(n));
            case "cmd-fit" -> commandBody(digits(n - commandBody("").length));
            case "dispatch-number" -> ("{\"device_id\":\"dev-1\",\"gateway_id\":\"gw-1\",\"session_generation\":"
                    + digits(n) + "}").getBytes(StandardCharsets.US_ASCII);
            case "lease-number" -> ("{\"device_id\":\"dev-1\",\"ttl_seconds\":" + digits(n) + "}")
                    .getBytes(StandardCharsets.US_ASCII);
            case "unknown-number" -> ("{\"device_id\":\"dev-1\",\"zzz\":" + digits(n) + "}")
                    .getBytes(StandardCharsets.US_ASCII);
            default -> throw new IllegalStateException("unknown spec " + spec);
        };
    }

    static Class<?> target(String name) {
        return switch (name) {
            case "session" -> SessionReq.class;
            case "lease" -> LeaseReq.class;
            case "command" -> CommandReq.class;
            case "dispatch" -> DispatchReq.class;
            case "ack" -> AckReq.class;
            default -> throw new IllegalStateException("unknown target " + name);
        };
    }

    static void compare(List<String> problems, String label, JsonNode go, Outcome got) {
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
            problems.add(label + ": Java rejects (" + got.error() + "), Go accepts");
            return;
        }
        byte[] written = got.written().getBytes(StandardCharsets.UTF_8);
        if (go.hasNonNull("valueSha256")) {
            String sha = sha256(written);
            if (written.length != go.get("valueLength").asInt() || !sha.equals(go.get("valueSha256").asString())) {
                problems.add(label + ": value length " + written.length + " sha " + sha + ", Go "
                        + go.get("valueLength").asInt() + " " + go.get("valueSha256").asString());
            }
            return;
        }
        if (go.hasNonNull("valueHex")) {
            problems.add(label + ": Go's value is not UTF-8, Java accepted " + abbreviate(got.written()));
            return;
        }
        String want = go.get("value").asString();
        if (!want.equals(got.written())) {
            problems.add(label + ":\n  want " + abbreviate(want) + "\n  got  " + abbreviate(got.written()));
        }
    }

    private static boolean rawRefusal(Outcome got) {
        return got.error() instanceof JacksonException e
                && String.valueOf(e.getMessage()).contains("json.RawMessage holds ill-formed UTF-8");
    }

    static String sha256(byte[] b) {
        try {
            return HEX.formatHex(MessageDigest.getInstance("SHA-256").digest(b));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    static boolean wellFormed(byte[] b) {
        for (int i = 0; i < b.length; ) {
            int n = GoInput.runeSize(b, i, b.length);
            if (n == 0) {
                return false;
            }
            i += n;
        }
        return true;
    }

    private static String abbreviate(String s) {
        if (s == null) {
            return "null";
        }
        return s.length() <= 200 ? s : s.substring(0, 100) + "...(" + s.length() + ")";
    }

    record Entry(String label, boolean text, Read read) {}

    @FunctionalInterface
    interface Read {
        Object read(byte[] in, Class<?> type) throws Exception;
    }

    record Outcome(Throwable error, String written) {
        @Override
        public String toString() {
            return error != null ? String.valueOf(error) : abbreviate(written);
        }
    }

    static Outcome run(Entry e, byte[] in, Class<?> type) {
        Object v;
        try {
            v = e.read().read(in, type);
        } catch (Throwable t) {
            return new Outcome(t, null);
        }
        return new Outcome(null, GoJson.write(v));
    }

    static List<Entry> restEntries() {
        return List.of(
                new Entry("restReader(byte[])", false, (in, t) -> GoJson.restReader().forType(t).readValue(in)),
                new Entry("restReader(InputStream)", false,
                        (in, t) -> GoJson.restReader().forType(t).readValue(new ByteArrayInputStream(in))),
                new Entry("restReader(String)", true,
                        (in, t) -> GoJson.restReader().forType(t).readValue(new String(in, StandardCharsets.UTF_8))));
    }

    static List<Entry> mapperEntries() {
        return List.of(
                new Entry("mapper(byte[])", false, (in, t) -> GoJson.mapper().readValue(in, t)),
                new Entry("GoJson.read(String)", true, (in, t) -> GoJson.read(new String(in, StandardCharsets.UTF_8), t)));
    }

    static List<Entry> journalEntries() {
        ObjectReader r = GoJson.strictReader();
        return List.of(
                new Entry("strictReader(byte[])", false, (in, t) -> r.forType(t).readValue(in)),
                new Entry("strictReader(String)", true,
                        (in, t) -> r.forType(t).readValue(new String(in, StandardCharsets.UTF_8))));
    }

    // ---- request mirrors: the anonymous structs of server.go, as control-api's Requests declares them -----------

    /** {@code uint64}: {@code strconv.ParseUint(literal, 10, 64)}; above {@code Long.MAX_VALUE} fails (D-7). */
    static final class Uint64 extends ValueDeserializer<Long> {
        @Override
        public Long deserialize(JsonParser p, DeserializationContext ctxt) {
            if (p.currentToken() != JsonToken.VALUE_NUMBER_INT) {
                return (Long) ctxt.handleUnexpectedToken(Long.class, p);
            }
            String text = p.getString();
            if (text.startsWith("-")) {
                throw new IllegalArgumentException("json: cannot unmarshal number " + text + " into uint64");
            }
            return Long.parseLong(text);
        }
    }

    @JsonPropertyOrder({"device_id", "display_name", "adapter_type", "capabilities", "last_seen_at", "state"})
    static final class DeviceReq {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String id = "";
        @JsonProperty("display_name") @JsonSetter(nulls = Nulls.SKIP) public String displayName = "";
        @JsonProperty("adapter_type") @JsonSetter(nulls = Nulls.SKIP) public String adapterType = "";
        @JsonProperty("capabilities") public List<String> capabilities;
        @JsonProperty("last_seen_at") @JsonSetter(nulls = Nulls.SKIP) public GoTime.Value lastSeenAt = GoTime.ZERO;
        @JsonProperty("state") @JsonSetter(nulls = Nulls.SKIP) public String state = "";
    }

    @JsonPropertyOrder({"device", "gateway_id"})
    static final class SessionReq {
        @JsonProperty("device") @JsonSetter(nulls = Nulls.SKIP) public DeviceReq device = new DeviceReq();
        @JsonProperty("gateway_id") @JsonSetter(nulls = Nulls.SKIP) public String gatewayId = "";
    }

    @JsonPropertyOrder({"device_id", "ttl_seconds"})
    static final class LeaseReq {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        @JsonProperty("ttl_seconds") @JsonInclude(JsonInclude.Include.NON_NULL) public Long ttlSeconds;
    }

    @JsonPropertyOrder({"device_id", "lease_id", "idempotency_key", "command_type", "payload", "delivery_policy",
        "expires_at"})
    static final class CommandReq {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        @JsonProperty("lease_id") @JsonSetter(nulls = Nulls.SKIP) public String leaseId = "";
        @JsonProperty("idempotency_key") @JsonSetter(nulls = Nulls.SKIP) public String idempotencyKey = "";
        @JsonProperty("command_type") @JsonSetter(nulls = Nulls.SKIP) public String type = "";
        @JsonProperty("payload") @JsonDeserialize(using = RawJson.Deserializer.class)
                @JsonSerialize(using = RawJson.Serializer.class) public String payload;
        @JsonProperty("delivery_policy") @JsonSetter(nulls = Nulls.SKIP) public String deliveryPolicy = "";
        @JsonProperty("expires_at") @JsonSetter(nulls = Nulls.SKIP) public GoTime.Value expiresAt = GoTime.ZERO;
    }

    @JsonPropertyOrder({"device_id", "gateway_id", "session_generation"})
    static final class DispatchReq {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        @JsonProperty("gateway_id") @JsonSetter(nulls = Nulls.SKIP) public String gatewayId = "";
        @JsonProperty("session_generation") @JsonSetter(nulls = Nulls.SKIP) @JsonDeserialize(using = Uint64.class)
        public long generation;
    }

    @JsonPropertyOrder({"device_id", "gateway_id", "session_generation", "lease_epoch", "device_sequence", "result",
        "detail"})
    static final class AckReq {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        @JsonProperty("gateway_id") @JsonSetter(nulls = Nulls.SKIP) public String gatewayId = "";
        @JsonProperty("session_generation") @JsonSetter(nulls = Nulls.SKIP) @JsonDeserialize(using = Uint64.class)
        public long generation;
        @JsonProperty("lease_epoch") @JsonSetter(nulls = Nulls.SKIP) @JsonDeserialize(using = Uint64.class)
        public long leaseEpoch;
        @JsonProperty("device_sequence") @JsonSetter(nulls = Nulls.SKIP) @JsonDeserialize(using = Uint64.class)
        public long deviceSequence;
        @JsonProperty("result") @JsonSetter(nulls = Nulls.SKIP) public String result = "";
        @JsonProperty("detail") @JsonSetter(nulls = Nulls.SKIP) public String detail = "";
    }
}
