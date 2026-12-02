package dev.fleetrelay.gateway.delivery;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.google.protobuf.CodedInputStream;
import com.google.protobuf.Struct;
import com.google.protobuf.Value;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.List;
import org.junit.jupiter.api.Test;

/**
 * {@link DeliveryLoop#structPayload} against the Struct {@code routeMessage} builds
 * (cmd/stream-gateway/main.go:273-275). The golden is {@code payloadgen.txt}: 80 hand-written rows, 200
 * {@code mid-} rows that force {@code strconv}'s decimal fallback on long integer parts, and 1000 {@code rnd-}
 * number literals from fixed seeds.
 */
class DeliveryStructPayloadDiffTest {

    private static final long NEGATIVE_ZERO = 0x8000_0000_0000_0000L;

    /** 1+2^-53 written out exactly, as in {@code payloadgen.go.txt}. */
    private static final String HALFWAY = "1.00000000000000011102230246251565404236316680908203125";

    @Test
    void matchesGoPayloadStruct() throws Exception {
        String text;
        try (InputStream in = DeliveryStructPayloadDiffTest.class.getResourceAsStream("/go-fixtures/payloadgen.txt")) {
            text = new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
        int rows = 0;
        int longRandom = 0;
        int longMid = 0;
        List<String> mismatches = new ArrayList<>();
        for (String line : text.split("\n", -1)) {
            if (line.isEmpty()) {
                continue;
            }
            String[] parts = line.split("\t", -1);
            assertEquals(3, parts.length, line);
            String id = parts[0];
            String spec = parts[1];
            String payload = expand(spec);
            if (spec.equals("mib")) {
                assertEquals(1 << 20, payload.getBytes(StandardCharsets.UTF_8).length, id);
            }
            if (integerDigits(payload) > 800) {
                if (id.startsWith("rnd-")) {
                    longRandom++;
                } else if (id.startsWith("mid-")) {
                    longMid++;
                }
            }
            Struct got = DeliveryLoop.structPayload(payload);
            byte[] raw = parts[2].isEmpty() ? new byte[0] : HexFormat.of().parseHex(parts[2]);
            CodedInputStream in = CodedInputStream.newInstance(raw);
            in.setRecursionLimit(10_000);
            Struct want = Struct.parseFrom(in);
            // Every row is compared, so one run names every row that differs.
            try {
                assertSame(id, want, got);
                assertContractRow(id, got);
            } catch (AssertionError mismatch) {
                mismatches.add(mismatch.getMessage());
            }
            rows++;
        }
        assertEquals(List.of(), mismatches, "rows that differ from Go");
        assertEquals(1280, rows);
        // The batches keep covering integer parts past the decimal's 800 digits, where the path matters.
        assertTrue(longRandom >= 150, "random rows past 800 integer digits: " + longRandom);
        assertTrue(longMid >= 100, "midpoint rows past 800 integer digits: " + longMid);
    }

    /** Integer digits of the number at {"k":...}, leading zeros not counted; 0 for other payloads. */
    private static int integerDigits(String payload) {
        if (!payload.startsWith("{\"k\":") || !payload.endsWith("}")) {
            return 0;
        }
        String number = payload.substring(5, payload.length() - 1);
        int i = number.startsWith("-") ? 1 : 0;
        while (i < number.length() && number.charAt(i) == '0') {
            i++;
        }
        int digits = 0;
        while (i < number.length() && Character.isDigit(number.charAt(i))) {
            digits++;
            i++;
        }
        return digits;
    }

    /**
     * {@code encoding/json} accepts 10_000 open containers and rejects 10_001 (scanner.go maxNestingDepth; the
     * golden's {@code depth10001} row is Go's empty Struct). The deepest accepted payload converts on a virtual
     * thread, the delivery loop's kind, without a stack overflow. The result is walked without recursion.
     */
    @Test
    void nestingUpToGoLimitConvertsWithoutTheStack() throws Exception {
        Object[] result = new Object[1];
        Thread worker = Thread.ofVirtual().start(() -> {
            try {
                result[0] = DeliveryLoop.structPayload(expand("depth:10000"));
            } catch (Throwable failure) {
                result[0] = failure;
            }
        });
        worker.join();
        // The message is built only on failure: Struct.toString recurses and would overflow here.
        assertTrue(result[0] instanceof Struct, () -> String.valueOf(result[0]));
        Value value = ((Struct) result[0]).getFieldsOrThrow("k");
        int depth = 1;
        while (value.hasListValue()) {
            assertEquals(1, value.getListValue().getValuesCount());
            value = value.getListValue().getValues(0);
            depth++;
        }
        assertEquals(10_000, depth);
        assertEquals(1.0, value.getNumberValue());
        assertEquals(0, DeliveryLoop.structPayload(expand("depth:10001")).getFieldsCount());
    }

    /** Rows the contract names, checked on the Java value as well as against the golden bytes. */
    private static void assertContractRow(String id, Struct got) {
        switch (id) {
            case "neg0", "neg0dot", "neg1em400", "ws" -> assertEquals(NEGATIVE_ZERO,
                    Double.doubleToRawLongBits(got.getFieldsOrThrow("k").getNumberValue()), id);
            case "e400", "nege309", "nines309", "nines310", "nines311", "nines400", "nines10001" ->
                    assertEquals(Value.KindCase.NULL_VALUE, got.getFieldsOrThrow("k").getKindCase(), id);
            case "lead309" -> assertTrue(Double.isFinite(got.getFieldsOrThrow("k").getNumberValue()), id);
            case "lead310" -> assertEquals(Value.KindCase.NULL_VALUE, got.getFieldsOrThrow("k").getKindCase(), id);
            case "mib" -> assertEquals(Value.KindCase.NULL_VALUE, got.getFieldsOrThrow("").getKindCase(), id);
            case "nines400beside", "nines309beside" -> {
                assertEquals(1.0, got.getFieldsOrThrow("a").getNumberValue(), id);
                assertEquals(Value.KindCase.NULL_VALUE, got.getFieldsOrThrow("b").getKindCase(), id);
                assertEquals("z", got.getFieldsOrThrow("c").getStringValue(), id);
            }
            case "lone-high" -> assertEquals("\uFFFDx", got.getFieldsOrThrow("s").getStringValue(), id);
            case "lone-low-key" -> assertEquals(1.0, got.getFieldsOrThrow("\uFFFD").getNumberValue(), id);
            case "pair" -> assertEquals("\uD83D\uDE00", got.getFieldsOrThrow("s").getStringValue(), id);
            case "high-high-low", "high-raw" -> assertEquals(Character.toString(0xFFFD)
                    + Character.toString(id.equals("high-raw") ? 0x1F600 : 0x10000),
                    got.getFieldsOrThrow("s").getStringValue(), id);
            case "half-exact" -> assertEquals(1.0, got.getFieldsOrThrow("k").getNumberValue(), id);
            case "half-up-755", "half-up-855" -> assertEquals(Math.nextUp(1.0),
                    got.getFieldsOrThrow("k").getNumberValue(), id);
            case "trailing-zeros-over", "huge-exp" ->
                    assertEquals(Value.KindCase.NULL_VALUE, got.getFieldsOrThrow("k").getKindCase(), id);
            case "neg-zero-huge-exp", "tiny-exp" -> assertEquals(NEGATIVE_ZERO,
                    Double.doubleToRawLongBits(got.getFieldsOrThrow("k").getNumberValue()), id);
            case "depth10001" -> assertEquals(0, got.getFieldsCount(), id);
            // Past 800 integer digits: Eisel-Lemire decides these, and counts every digit.
            case "lead1-1000-em900" -> assertEquals(1e99, got.getFieldsOrThrow("k").getNumberValue(), id);
            case "lead1-851-em800" -> assertEquals(1e50, got.getFieldsOrThrow("k").getNumberValue(), id);
            case "nines900-frac-em600" -> assertEquals(1e300, got.getFieldsOrThrow("k").getNumberValue(), id);
            case "lead1-821-em790" -> assertEquals(1e30, got.getFieldsOrThrow("k").getNumberValue(), id);
            // 800 digits is the value. Past that Go falls back to the decimal, whose decimal point stops at 800
            // digits: 1e9 where the value is 1e10 and 1e11, 1e199 where it overflows, and 1+2^-53 read 10^55 too small.
            case "lead1-800-em790", "lead1-801-em790", "lead1-802-em790" ->
                    assertEquals(1e9, got.getFieldsOrThrow("k").getNumberValue(), id);
            case "lead1-1001-em600" -> assertEquals(1e199, got.getFieldsOrThrow("k").getNumberValue(), id);
            case "half-int-854" -> assertEquals(1.0000000000000002e-55, got.getFieldsOrThrow("k").getNumberValue(),
                    id);
            case "pow53p1" -> assertEquals(Double.doubleToRawLongBits(9007199254740992.0),
                    Double.doubleToRawLongBits(got.getFieldsOrThrow("k").getNumberValue()), id);
            case "array", "str", "num", "true", "false", "null", "invalid", "invalid-word", "trailing", "spaces",
                    "empty" -> assertEquals(0, got.getFieldsCount(), id);
            case "repeat" -> assertEquals("last", got.getFieldsOrThrow("k").getStringValue(), id);
            case "repeat-null" -> assertEquals(Value.KindCase.NULL_VALUE, got.getFieldsOrThrow("k").getKindCase(), id);
            case "repeat-back" -> assertEquals(2.0, got.getFieldsOrThrow("k").getNumberValue(), id);
            case "nested" -> {
                assertEquals(1.0, got.getFieldsOrThrow("ok").getNumberValue(), id);
                assertEquals(Value.KindCase.NULL_VALUE, got.getFieldsOrThrow("bad").getKindCase(), id);
                assertEquals("x", got.getFieldsOrThrow("s").getStringValue(), id);
                assertEquals(false, got.getFieldsOrThrow("tail").getBoolValue(), id);
                Value arr = got.getFieldsOrThrow("arr");
                assertEquals(Value.KindCase.NULL_VALUE, arr.getListValue().getValues(1).getKindCase(), id);
                Struct inner = arr.getListValue().getValues(3).getStructValue();
                assertEquals(0.0, inner.getFieldsOrThrow("inner").getNumberValue(), id);
                assertEquals(true, inner.getFieldsOrThrow("keep").getBoolValue(), id);
            }
            default -> {
            }
        }
    }

    private static void assertSame(String id, Struct want, Struct got) {
        assertEquals(want.getFieldsCount(), got.getFieldsCount(), id);
        for (var entry : want.getFieldsMap().entrySet()) {
            assertTrue(got.containsFields(entry.getKey()), id + " missing " + entry.getKey());
            assertSameValue(id + "." + entry.getKey(), entry.getValue(), got.getFieldsOrThrow(entry.getKey()));
        }
    }

    private static void assertSameValue(String id, Value want, Value got) {
        assertEquals(want.getKindCase(), got.getKindCase(), id);
        switch (want.getKindCase()) {
            case NUMBER_VALUE -> assertEquals(Double.doubleToRawLongBits(want.getNumberValue()),
                    Double.doubleToRawLongBits(got.getNumberValue()), id);
            case STRING_VALUE -> assertEquals(want.getStringValue(), got.getStringValue(), id);
            case BOOL_VALUE -> assertEquals(want.getBoolValue(), got.getBoolValue(), id);
            case NULL_VALUE -> {
            }
            case STRUCT_VALUE -> assertSame(id, want.getStructValue(), got.getStructValue());
            case LIST_VALUE -> {
                assertEquals(want.getListValue().getValuesCount(), got.getListValue().getValuesCount(), id);
                for (int i = 0; i < want.getListValue().getValuesCount(); i++) {
                    assertSameValue(id + "[" + i + "]", want.getListValue().getValues(i), got.getListValue().getValues(i));
                }
            }
            default -> assertEquals(want, got, id);
        }
    }

    /**
     * Same expansion as {@code payloadgen.go.txt}. {@code mib} is {@code {"":} plus nines plus {@code }} and is
     * exactly 1 MiB. {@code lead1} is a 1 followed by zeros, which stays finite at 309 digits ({@code 10^308}).
     */
    static String expand(String spec) {
        if (spec.equals("spaces")) {
            return "   ";
        }
        if (spec.equals("mib")) {
            return object("", nines((1 << 20) - 5));
        }
        if (spec.startsWith("json:")) {
            return spec.substring("json:".length());
        }
        if (spec.startsWith("nines:")) {
            String rest = spec.substring("nines:".length());
            boolean beside = false;
            if (rest.endsWith(":beside")) {
                beside = true;
                rest = rest.substring(0, rest.length() - ":beside".length());
            }
            int n = Integer.parseInt(rest);
            if (beside) {
                return "{\"a\":1,\"b\":" + nines(n) + ",\"c\":\"z\"}";
            }
            return object("k", nines(n));
        }
        if (spec.startsWith("half:")) {
            int zeros = Integer.parseInt(spec.substring("half:".length()));
            return "{\"k\":" + HALFWAY + "0".repeat(zeros) + "1}";
        }
        if (spec.startsWith("depth:")) {
            int n = Integer.parseInt(spec.substring("depth:".length()));
            return "{\"k\":" + "[".repeat(n - 1) + "1" + "]".repeat(n - 1) + "}";
        }
        if (spec.startsWith("lead1:")) {
            int n = Integer.parseInt(spec.substring("lead1:".length()));
            char[] digits = new char[n];
            digits[0] = '1';
            Arrays.fill(digits, 1, n, '0');
            return object("k", new String(digits));
        }
        if (spec.startsWith("lit:")) {
            StringBuilder number = new StringBuilder();
            for (String piece : spec.substring("lit:".length()).split("\\|", -1)) {
                if (piece.length() > 2 && piece.charAt(0) >= '0' && piece.charAt(0) <= '9' && piece.charAt(1) == '*') {
                    number.append(piece.substring(0, 1).repeat(Integer.parseInt(piece.substring(2))));
                    continue;
                }
                number.append(piece);
            }
            return object("k", number.toString());
        }
        if (spec.startsWith("rnd:")) {
            return object("k", random(Long.parseUnsignedLong(spec.substring("rnd:".length()))));
        }
        throw new IllegalArgumentException(spec);
    }

    /** Integer-part lengths of {@code random}, as in {@code payloadgen.go.txt}. */
    private static final int[] RANDOM_LENGTHS = {1, 2, 5, 15, 17, 18, 19, 20, 21, 25, 40, 100, 309, 310, 400, 790,
        799, 800, 801, 805, 820, 850, 900, 1000, 1200};

    /** {@code random(seed)} of {@code payloadgen.go.txt}, draw for draw. */
    private static String random(long seed) {
        SplitMix r = new SplitMix(seed);
        StringBuilder s = new StringBuilder();
        if (r.intn(2) == 0) {
            s.append('-');
        }
        int n = RANDOM_LENGTHS[r.intn(RANDOM_LENGTHS.length)];
        boolean zeros = r.intn(2) == 0;
        s.append((char) ('1' + r.intn(9)));
        for (int i = 1; i < n; i++) {
            if (zeros && r.intn(4) != 0) {
                s.append('0');
            } else {
                s.append((char) ('0' + r.intn(10)));
            }
        }
        if (r.intn(3) == 0) {
            s.append('.');
            int f = 1 + r.intn(30);
            for (int i = 0; i < f; i++) {
                s.append((char) ('0' + r.intn(10)));
            }
        }
        if (r.intn(4) != 0) {
            int e;
            if (r.intn(2) == 0) {
                e = -(n - 1) + r.intn(40) - 20;
            } else {
                e = r.intn(1300) - 650;
            }
            if (r.intn(3) == 0) {
                e -= r.intn(320);
            }
            s.append('e').append(e);
        }
        return s.toString();
    }

    /** splitmix64, the generator of {@code payloadgen.go.txt}. */
    private static final class SplitMix {
        private long state;

        SplitMix(long seed) {
            state = seed;
        }

        long next() {
            state += 0x9E37_79B9_7F4A_7C15L;
            long z = state;
            z = (z ^ (z >>> 30)) * 0xBF58_476D_1CE4_E5B9L;
            z = (z ^ (z >>> 27)) * 0x94D0_49BB_1331_11EBL;
            return z ^ (z >>> 31);
        }

        int intn(int n) {
            return (int) ((next() >>> 1) % n);
        }
    }

    private static String nines(int n) {
        char[] digits = new char[n];
        Arrays.fill(digits, '9');
        return new String(digits);
    }

    private static String object(String key, String number) {
        return "{\"" + key + "\":" + number + "}";
    }
}
