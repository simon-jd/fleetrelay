package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.runtime.GoMux;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;

/** One route table for the filter and the router, Go's ten patterns, and no client-side UUID parsing (F27). */
class RoutesTest {

    @Test
    void patternsAreGosTen() {
        assertThat(ControlHttp.PATTERNS).containsExactly(
                "GET /healthz", "GET /readyz", "GET /metrics", "GET /v1/devices", "POST /v1/sessions",
                "POST /v1/leases/acquire", "POST /v1/commands", "GET /v1/commands/{id}",
                "POST /v1/commands/{id}/dispatched", "POST /v1/commands/{id}/ack");
        GoMux mux = ControlHttp.mux();
        for (String pattern : ControlHttp.PATTERNS) {
            String[] parts = pattern.split(" ", 2);
            GoMux.Decision d = mux.decide(parts[0], parts[1].replace("{id}", "x"), null);
            assertThat(d.kind).isEqualTo(GoMux.Kind.MATCH);
            assertThat(d.pattern).isEqualTo(pattern);
        }
    }

    @Test
    void pathIdIsGoUnescapedWithoutParsing() {
        assertThat(ControlHttp.pathId("/v1/commands/%41/ack")).isEqualTo("A");
        assertThat(ControlHttp.pathId("/v1/commands/a+b;x=1")).isEqualTo("a+b;x=1");
        assertThat(ControlHttp.pathId("/v1/commands/not-a-uuid")).isEqualTo("not-a-uuid");
    }

    @Test
    void noUuidParsingInMainSources() throws Exception {
        try (Stream<Path> files = Files.walk(Path.of("src/main/java"))) {
            List<Path> offenders = files.filter(p -> p.toString().endsWith(".java")).filter(p -> {
                try {
                    return Files.readString(p).contains("UUID.fromString");
                } catch (java.io.IOException e) {
                    throw new IllegalStateException(e);
                }
            }).toList();
            assertThat(offenders).isEmpty();
        }
    }

    /**
     * The REST reader matches names exactly, then under Go's fold, taking the first declared field on a tie, and
     * merges only struct and {@code []string} members (core {@code GoNames}). That is Go's behaviour as long as every
     * request name is ASCII, no two fold alike, and every field is a string, number, time, raw payload, struct
     * (a class, not a record or map) or {@code []string}. Go's fold table itself is pinned in core's
     * {@code RestDecodeDifferentialTest}.
     */
    @Test
    void requestTypesFitTheRestReadersRules() {
        List<String> problems = new java.util.ArrayList<>();
        for (Class<?> type : Requests.class.getDeclaredClasses()) {
            if (type == Requests.Uint64.class) {
                continue;
            }
            java.util.Map<String, String> byFold = new java.util.HashMap<>();
            for (java.lang.reflect.Field f : type.getDeclaredFields()) {
                com.fasterxml.jackson.annotation.JsonProperty p =
                        f.getAnnotation(com.fasterxml.jackson.annotation.JsonProperty.class);
                if (p == null) {
                    continue;
                }
                String name = p.value();
                if (!name.chars().allMatch(c -> c < 0x80)) {
                    problems.add(type.getSimpleName() + "." + name + " is not ASCII");
                }
                String prev = byFold.put(name.toUpperCase(java.util.Locale.ROOT), name);
                if (prev != null) {
                    problems.add(type.getSimpleName() + ": " + prev + " and " + name + " fold alike");
                }
                Class<?> t = f.getType();
                boolean ok = t == String.class || t == long.class || t == Long.class
                        || t == dev.fleetrelay.core.json.GoTime.Value.class
                        || (t == List.class && f.getGenericType().getTypeName().equals("java.util.List<java.lang.String>"))
                        || t.getEnclosingClass() == Requests.class && !t.isRecord();
                if (!ok) {
                    problems.add(type.getSimpleName() + "." + name + ": " + f.getGenericType());
                }
            }
            assertThat(byFold).as(type.getSimpleName()).isNotEmpty();
        }
        assertThat(problems).isEmpty();
    }

    /**
     * P3-4: {@code Requests} declares, field by field and in Go's order, what core's
     * {@code rest-request-fields.txt} lists (JSON name, Java type, null handling, deserializer, initial value). Core's
     * {@code RestDecodeDifferentialTest} checks its request mirrors against the same file and decodes every
     * {@code rest-*} row into them, so those rows' results hold for the types control-api binds. A dropped
     * {@code Nulls.SKIP}, say, changes a line here.
     */
    @Test
    void requestsMatchTheRequestFieldTable() throws Exception {
        java.util.Map<Class<?>, String> structs = new java.util.LinkedHashMap<>();
        structs.put(Requests.DeviceIn.class, "device");
        structs.put(Requests.SessionIn.class, "session");
        structs.put(Requests.LeaseIn.class, "lease");
        structs.put(Requests.CommandIn.class, "command");
        structs.put(Requests.DispatchIn.class, "dispatch");
        structs.put(Requests.AckIn.class, "ack");
        assertThat(java.util.Arrays.stream(Requests.class.getDeclaredClasses())
                .filter(c -> c != Requests.Uint64.class)).containsExactlyInAnyOrderElementsOf(structs.keySet());
        List<String> declared = new java.util.ArrayList<>();
        for (Class<?> type : structs.keySet()) {
            declared.addAll(describeFields(type, structs));
        }
        Path table = DecodeReplay.repoRoot().resolve("java/fleetrelay-core/src/test/resources/rest-request-fields.txt");
        List<String> want = new java.util.ArrayList<>();
        for (String line : Files.readAllLines(table)) {
            String t = line.strip();
            if (!t.isEmpty() && !t.startsWith("#")) {
                want.add(String.join(" ", t.split("\\s+")));
            }
        }
        assertThat(declared).containsExactlyElementsOf(want);
    }

    /** One table line per {@code @JsonProperty} field, in declaration order (core's {@code describeFields}). */
    static List<String> describeFields(Class<?> type, java.util.Map<Class<?>, String> structs) throws Exception {
        var ctor = type.getDeclaredConstructor();
        ctor.setAccessible(true);
        Object fresh = ctor.newInstance();
        List<String> out = new java.util.ArrayList<>();
        for (java.lang.reflect.Field f : type.getDeclaredFields()) {
            com.fasterxml.jackson.annotation.JsonProperty p =
                    f.getAnnotation(com.fasterxml.jackson.annotation.JsonProperty.class);
            if (p == null || java.lang.reflect.Modifier.isStatic(f.getModifiers())) {
                continue;
            }
            String javaType = structs.containsKey(f.getType()) ? structs.get(f.getType())
                    : f.getGenericType().getTypeName().replace("java.lang.", "").replace("java.util.", "")
                            .replace("dev.fleetrelay.core.json.GoTime$Value", "GoTime.Value");
            com.fasterxml.jackson.annotation.JsonSetter setter =
                    f.getAnnotation(com.fasterxml.jackson.annotation.JsonSetter.class);
            String nulls = setter == null || setter.nulls() == com.fasterxml.jackson.annotation.Nulls.DEFAULT ? "SET"
                    : setter.nulls().name();
            tools.jackson.databind.annotation.JsonDeserialize d =
                    f.getAnnotation(tools.jackson.databind.annotation.JsonDeserialize.class);
            String deserializer = d == null || d.using() == tools.jackson.databind.ValueDeserializer.None.class ? "-"
                    : d.using().getEnclosingClass() == dev.fleetrelay.core.json.RawJson.class
                            ? "RawJson." + d.using().getSimpleName() : d.using().getSimpleName();
            f.setAccessible(true);
            Object v = f.get(fresh);
            String initial = v == null ? "null" : v instanceof String str ? "\"" + str + "\""
                    : dev.fleetrelay.core.json.GoTime.ZERO.equals(v) ? "GoTime.ZERO"
                    : structs.containsKey(v.getClass()) ? "new" : String.valueOf(v);
            out.add(String.join(" ", structs.get(type), p.value(), javaType, nulls, deserializer, initial));
        }
        return out;
    }
}
