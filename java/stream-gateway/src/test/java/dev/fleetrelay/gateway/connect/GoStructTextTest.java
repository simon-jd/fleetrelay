package dev.fleetrelay.gateway.connect;

import static org.junit.jupiter.api.Assertions.assertEquals;

import com.google.protobuf.ListValue;
import com.google.protobuf.Struct;
import com.google.protobuf.Value;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;
import org.junit.jupiter.api.Test;

/** The committed Go prototext golden is the authority for {@link GoStructText}. */
class GoStructTextTest {

    @Test
    void matchesGoGolden() throws Exception {
        Map<String, Struct> cases = cases();
        String text;
        try (InputStream in = GoStructTextTest.class.getResourceAsStream("/go-fixtures/structgen.txt")) {
            text = new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
        int seen = 0;
        for (String line : text.split("\n", -1)) {
            if (line.isEmpty()) {
                continue;
            }
            int tab = line.indexOf('\t');
            String name = line.substring(0, tab);
            String expected = line.substring(tab + 1);
            assertEquals(expected, GoStructText.format(cases.get(name)), name);
            seen++;
        }
        assertEquals(cases.size(), seen);
    }

    private static Map<String, Struct> cases() {
        Map<String, Struct> cases = new LinkedHashMap<>();
        cases.put("empty", Struct.getDefaultInstance());
        cases.put("int", struct(Map.of("k", num(1))));
        cases.put("fraction", struct(Map.of("k", num(1.5))));
        cases.put("small", struct(Map.of("k", num(1e-7))));
        cases.put("large", struct(Map.of("k", num(1e6))));
        cases.put("negzero", struct(Map.of("k", num(-0.0))));
        cases.put("inf", struct(Map.of("k", num(Double.POSITIVE_INFINITY))));
        cases.put("neginf", struct(Map.of("k", num(Double.NEGATIVE_INFINITY))));
        cases.put("nan", struct(Map.of("k", num(Double.NaN))));
        cases.put("bools", struct(Map.of("t", bool(true), "f", bool(false))));
        cases.put("null", struct(Map.of("k", Value.newBuilder().setNullValueValue(0).build())));
        cases.put("quote", struct(Map.of("s", str("say \"hi\"\n\t\\it's"))));
        cases.put("ctrl", struct(Map.of("s", str("\u0001\u007f"))));
        cases.put("latin", struct(Map.of("s", str("\u0080\u009f"))));
        cases.put("utf8", struct(Map.of("s", str("你好"))));
        cases.put("list", struct(Map.of("xs", Value.newBuilder().setListValue(ListValue.newBuilder()
                .addValues(num(1)).addValues(str("a")).addValues(Value.newBuilder().setNullValueValue(0).build())
                .build()).build())));
        cases.put("nested", struct(Map.of("inner", Value.newBuilder()
                .setStructValue(struct(Map.of("n", num(2)))).build())));
        Map<String, Value> keys = new LinkedHashMap<>();
        keys.put("b", num(1));
        keys.put("a", num(2));
        keys.put("A", num(3));
        keys.put("é", num(4));
        cases.put("keys", struct(keys));
        return cases;
    }

    private static Struct struct(Map<String, Value> fields) {
        return Struct.newBuilder().putAllFields(fields).build();
    }

    private static Value num(double value) {
        return Value.newBuilder().setNumberValue(value).build();
    }

    private static Value str(String value) {
        return Value.newBuilder().setStringValue(value).build();
    }

    private static Value bool(boolean value) {
        return Value.newBuilder().setBoolValue(value).build();
    }
}
