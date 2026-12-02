package dev.fleetrelay.core.json;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonSetter;
import com.fasterxml.jackson.annotation.Nulls;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.Delivery;
import java.io.IOException;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.lang.reflect.RecordComponent;
import java.net.URISyntaxException;
import java.net.URL;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.ObjectReader;
import tools.jackson.databind.exc.UnrecognizedPropertyException;

/**
 * Unit checks of {@link GoNames} and {@link GoStringSlice}: Go's name matching (exact first, then {@code foldName},
 * first declared field on a tie, no locale) on all three readers, records included; the REST reader's struct merge
 * and its non-object check; Go's {@code []string} backing-array reuse. The Go-generated differential rows are in
 * {@code RestDecodeDifferentialTest}.
 */
class GoNamesTest {

    private static final List<ObjectReader> ALL = List.of(
            GoJson.mapper().reader(), GoJson.restReader(), GoJson.strictReader());

    @Test
    void foldIsGosFoldNameWhereItReachesAscii() {
        assertThat(GoNames.fold("ſtate")).isEqualTo("STATE");
        assertThat(GoNames.fold("idempotency_\u212Aey")).isEqualTo("IDEMPOTENCY_KEY");
        assertThat(GoNames.fold("Device_Id")).isEqualTo("DEVICE_ID");
        // Go folds U+0130 and U+0131 to themselves; Java's toLowerCase/toUpperCase would map them onto i/I.
        assertThat(GoNames.fold("devİce_id")).isEqualTo("DEVİCE_ID");
        assertThat(GoNames.fold("devıce_id")).isEqualTo("DEVıCE_ID");
        assertThat(GoNames.fold("ß")).isEqualTo("ß");
        assertThat(GoNames.fold("plain")).isEqualTo("PLAIN");
    }

    @Test
    void recordsMatchFoldedNamesOnEveryReader() {
        String exact = "{\"command_id\":\"c\",\"status\":\"SUCCEEDED\",\"device_sequence\":3,\"payload\":{}}";
        for (ObjectReader r : ALL) {
            Command want = r.forType(Command.class).readValue(exact);
            for (String body : List.of(
                    "{\"command_id\":\"c\",\"ſtatus\":\"SUCCEEDED\",\"device_ſequence\":3,\"payload\":{}}",
                    "{\"COMMAND_ID\":\"c\",\"STATUS\":\"SUCCEEDED\",\"DEVICE_SEQUENCE\":3,\"PAYLOAD\":{}}",
                    "{\"Command_Id\":\"c\",\"\\u017ftatus\":\"SUCCEEDED\",\"device_sequence\":3,\"payload\":{}}")) {
                Command got = r.forType(Command.class).readValue(body);
                assertThat(got).as(body).isEqualTo(want);
                assertThat(got.status()).isEqualTo(CommandStatus.SUCCEEDED);
            }
        }
    }

    @Test
    void nestedRecordsMatchFoldedNames() {
        String body = "{\"COMMAND\":{\"ſtatus\":\"FAILED\",\"COMMAND_ID\":\"x\",\"payload\":null},\"attempt\":null}";
        for (ObjectReader r : ALL) {
            Delivery d = r.forType(Delivery.class).readValue(body);
            assertThat(d.command().id()).isEqualTo("x");
            assertThat(d.command().status()).isEqualTo(CommandStatus.FAILED);
        }
    }

    @Test
    void exactMatchWinsOverAnEarlierFoldMatch() {
        // Go: byExactName first. "AB" is declared second but is an exact match; "Ab" folds to both, first declared wins.
        assertThat(GoJson.restReader().forType(Tie.class).<Tie>readValue("{\"AB\":\"x\"}").upper).isEqualTo("x");
        Tie folded = GoJson.restReader().forType(Tie.class).readValue("{\"Ab\":\"y\"}");
        assertThat(folded.lower).isEqualTo("y");
        assertThat(folded.upper).isEmpty();
        for (ObjectReader r : ALL) {
            Tie t = r.forType(Tie.class).readValue("{\"aB\":\"z\"}");
            assertThat(t.lower).isEqualTo("z");
        }
    }

    @Test
    void unicodeLookalikesThatGoDoesNotFoldStayUnknown() {
        for (String name : List.of("devİce_id", "devıce_id", "DEVİCE_ID", "devіce_id")) {
            String body = "{\"" + name + "\":\"d\"}";
            assertThatThrownBy(() -> GoJson.restReader().forType(Pojo.class).readValue(body))
                    .as(name)
                    .isInstanceOfSatisfying(UnrecognizedPropertyException.class,
                            e -> assertThat(e.getPropertyName()).isEqualTo(name));
            assertThatThrownBy(() -> GoJson.strictReader().forType(Pojo.class).readValue(body))
                    .isInstanceOf(UnrecognizedPropertyException.class);
            Pojo ignored = GoJson.mapper().readValue(body, Pojo.class);
            assertThat(ignored.deviceId).isEmpty();
        }
    }

    @Test
    void noLocaleTakesPart() {
        Locale tr = Locale.forLanguageTag("tr-TR");
        for (ObjectReader r : ALL) {
            Pojo p = r.forType(Pojo.class).with(tr).readValue("{\"DEVICE_ID\":\"a\",\"ſtate\":\"S\"}");
            assertThat(p.deviceId).isEqualTo("a");
            assertThat(p.state).isEqualTo("S");
        }
        // Under tr, Java lower-cases U+0130 to 'i'; Go does not fold it, so the name stays unknown.
        for (ObjectReader r : List.of(GoJson.restReader(), GoJson.strictReader())) {
            assertThatThrownBy(() -> r.forType(Command.class).with(tr).readValue("{\"devİce_sequence\":1}"))
                    .isInstanceOf(UnrecognizedPropertyException.class);
        }
        Command c = GoJson.mapper().readerFor(Command.class).with(tr).readValue("{\"devİce_sequence\":1}");
        assertThat(c.deviceSequence()).isZero();
    }

    @Test
    void lastOccurrenceWinsAcrossSpellings() {
        for (ObjectReader r : ALL) {
            Pojo p = r.forType(Pojo.class).readValue("{\"state\":\"exact\",\"STATE\":\"folded\"}");
            assertThat(p.state).isEqualTo("folded");
            Pojo q = r.forType(Pojo.class).readValue("{\"ſTATE\":\"folded\",\"state\":\"exact\"}");
            assertThat(q.state).isEqualTo("exact");
        }
    }

    @Test
    void restMergesARepeatedStructKeyAndOtherReadersReplaceIt() {
        String body = "{\"inner\":{\"device_id\":\"a\",\"state\":\"s\"},\"INNER\":{\"display_name\":\"n\"}}";
        Outer rest = GoJson.restReader().forType(Outer.class).readValue(body);
        assertThat(rest.inner.deviceId).isEqualTo("a");
        assertThat(rest.inner.state).isEqualTo("s");
        assertThat(rest.inner.displayName).isEqualTo("n");
        Outer mapper = GoJson.mapper().readValue(body, Outer.class);
        assertThat(mapper.inner.deviceId).isEmpty();
        assertThat(mapper.inner.displayName).isEqualTo("n");
    }

    @Test
    void restRefusesANonObjectForARepeatedStructKey() {
        for (String later : List.of("\"x\"", "[]", "5", "true", "[{}]")) {
            String body = "{\"inner\":{\"device_id\":\"a\"},\"inner\":" + later + "}";
            assertThatThrownBy(() -> GoJson.restReader().forType(Outer.class).readValue(body)).as(later)
                    .isInstanceOf(tools.jackson.core.JacksonException.class);
        }
        // null is Go's no-op for a struct: the struct stays.
        Outer kept = GoJson.restReader().forType(Outer.class)
                .readValue("{\"inner\":{\"device_id\":\"a\"},\"inner\":null}");
        assertThat(kept.inner.deviceId).isEqualTo("a");
        // A first, non-repeated non-object value is refused too (Go: UnmarshalTypeError).
        assertThatThrownBy(() -> GoJson.restReader().forType(Outer.class).readValue("{\"inner\":\"x\"}"))
                .isInstanceOf(tools.jackson.core.JacksonException.class);
    }

    @Test
    void stringSliceReusesGosBackingArray() {
        assertThat(caps("[\"a\",\"b\"]", "[null]")).containsExactly("a");
        assertThat(caps("[\"a\",\"b\",\"c\"]", "[\"x\"]", "[null,null,null]")).containsExactly("x", "b", "c");
        assertThat(caps("[\"a\",\"b\"]", "[]", "[null,null]")).containsExactly("", "");
        assertThat(caps("[\"a\",\"b\"]", "null", "[null,null]")).containsExactly("", "");
        assertThat(caps("[null]")).containsExactly("");
        assertThat(caps("[\"a\",null]")).containsExactly("a", "");
        assertThat(caps("[]")).isEmpty();
        assertThat(caps("null")).isNull();
        assertThat(caps("[\"a\",\"b\",\"c\"]", "[\"x\"]", "[null,null,null,null,null]"))
                .containsExactly("x", "b", "c", "", "");
    }

    @Test
    void stringSliceRefusesWhatGoRefuses() {
        for (String bad : List.of("[[\"a\"]]", "[{}]", "[1]", "[true]", "\"a\"", "{}", "1")) {
            assertThatThrownBy(() -> caps(bad)).as(bad).isInstanceOf(tools.jackson.core.JacksonException.class);
        }
    }

    @Test
    void stringSliceOnlyOnTheRestReader() {
        Device d = GoJson.mapper().readValue("{\"capabilities\":[\"a\",null]}", Device.class);
        assertThat(d.capabilities).containsExactly("a", null);
        assertThat(d.capabilities).isNotInstanceOf(GoStringSlice.class);
        Device r = GoJson.restReader().forType(Device.class).readValue("{\"capabilities\":[\"a\",null]}");
        assertThat(r.capabilities).isInstanceOf(GoStringSlice.class).containsExactly("a", "");
    }

    /** Fold ties and non-ASCII names would make {@link GoNames.Names} rely on declaration order or skip folding. */
    @Test
    void coreModelNamesAreAsciiAndFoldDistinct() throws Exception {
        List<Class<?>> types = modelTypes();
        assertThat(types).hasSizeGreaterThan(10);
        List<String> problems = new ArrayList<>();
        for (Class<?> type : types) {
            Map<String, String> byFold = new HashMap<>();
            for (String name : jsonNames(type)) {
                if (!GoNames.isAscii(name)) {
                    problems.add(type.getSimpleName() + "." + name + " is not ASCII");
                }
                String prev = byFold.put(GoNames.fold(name), name);
                if (prev != null && !prev.equals(name)) {
                    problems.add(type.getSimpleName() + ": " + prev + " and " + name + " fold alike");
                }
            }
        }
        assertThat(problems).isEmpty();
    }

    private static List<String> caps(String... arrays) {
        StringBuilder body = new StringBuilder("{\"device\":{\"capabilities\":").append(arrays[0]).append('}');
        for (int i = 1; i < arrays.length; i++) {
            body.append(",\"device\":{\"capabilities\":").append(arrays[i]).append('}');
        }
        body.append('}');
        Session s = GoJson.restReader().forType(Session.class).readValue(body.toString());
        return s.device.capabilities;
    }

    static List<Class<?>> modelTypes() throws IOException, URISyntaxException, ClassNotFoundException {
        URL url = Command.class.getResource("Command.class");
        Path dir = Path.of(url.toURI()).getParent();
        List<Class<?>> out = new ArrayList<>();
        try (Stream<Path> files = Files.list(dir)) {
            for (Path f : files.sorted().toList()) {
                String n = f.getFileName().toString();
                if (n.endsWith(".class") && !n.startsWith("package-info")) {
                    out.add(Class.forName("dev.fleetrelay.core.model." + n.substring(0, n.length() - 6)));
                }
            }
        }
        return out;
    }

    /** Every {@code @JsonProperty} name on the type's record components, fields and methods. */
    static List<String> jsonNames(Class<?> type) {
        List<String> names = new ArrayList<>();
        if (type.isRecord()) {
            for (RecordComponent c : type.getRecordComponents()) {
                JsonProperty p = c.getAnnotation(JsonProperty.class);
                names.add(p != null && !p.value().isEmpty() ? p.value() : c.getName());
            }
            return names;
        }
        for (Field f : type.getDeclaredFields()) {
            JsonProperty p = f.getAnnotation(JsonProperty.class);
            if (p != null && !Modifier.isStatic(f.getModifiers())) {
                names.add(p.value().isEmpty() ? f.getName() : p.value());
            }
        }
        for (Method m : type.getDeclaredMethods()) {
            JsonProperty p = m.getAnnotation(JsonProperty.class);
            if (p != null && !p.value().isEmpty() && !names.contains(p.value())) {
                names.add(p.value());
            }
        }
        return names;
    }

    static final class Tie {
        @JsonProperty("ab") @JsonSetter(nulls = Nulls.SKIP) public String lower = "";
        @JsonProperty("AB") @JsonSetter(nulls = Nulls.SKIP) public String upper = "";
    }

    static final class Pojo {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        @JsonProperty("state") @JsonSetter(nulls = Nulls.SKIP) public String state = "";
    }

    static final class Device {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        @JsonProperty("display_name") @JsonSetter(nulls = Nulls.SKIP) public String displayName = "";
        @JsonProperty("capabilities") public List<String> capabilities;
        @JsonProperty("state") @JsonSetter(nulls = Nulls.SKIP) public String state = "";
    }

    static final class Outer {
        @JsonProperty("inner") @JsonSetter(nulls = Nulls.SKIP) public Device inner = new Device();
    }

    static final class Session {
        @JsonProperty("device") @JsonSetter(nulls = Nulls.SKIP) public Device device = new Device();
    }
}
