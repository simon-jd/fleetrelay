package dev.fleetrelay.core.json;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.Delivery;
import java.io.ByteArrayInputStream;
import java.io.StringReader;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.annotation.JsonDeserialize;
import tools.jackson.databind.annotation.JsonSerialize;
import tools.jackson.databind.json.JsonMapper;

/**
 * Differential checks against fixtures {@code wp3gen.go.txt} produced by running Go. {@code java/scripts/check-goldens}
 * regenerates those files and fails if they drift.
 */
class GoGoldenTest {

    private static final JsonMapper PLAIN = JsonMapper.builder().build();

    @Test
    void compactMatchesGo() throws Exception {
        JsonNode root = fixture("json-compact.json");
        for (JsonNode c : root.get("cases")) {
            byte[] in = compactInput(c);
            if (c.get("ok").asBoolean()) {
                byte[] got = GoJson.compactBytes(in);
                if (c.hasNonNull("output")) {
                    assertThat(new String(got, StandardCharsets.UTF_8))
                            .as(c.get("name").asString())
                            .isEqualTo(c.get("output").asString());
                }
                if (c.hasNonNull("outputB64")) {
                    assertThat(Base64.getEncoder().encodeToString(got))
                            .as(c.get("name").asString())
                            .isEqualTo(c.get("outputB64").asString());
                }
            } else {
                assertThatThrownBy(() -> GoJson.compactBytes(in)).as(c.get("name").asString());
            }
        }
        assertThat(root.get("wsError").asString()).isEqualTo(
                "{\"device_id\":\"d\",\"payload\":{\"message\":\"a\\u003cb \\u0026 c\\u003e\"},\"schema_version\":1,\"type\":\"error\"}");
        String zero = root.get("zeroDelivery").asString();
        assertThat(GoJson.write(new Delivery(null, null))).isEqualTo(zero);
        Delivery round = GoJson.read(zero, Delivery.class);
        assertThat(round.command().status()).isNull();
        assertThat(round.command().deliveryPolicy()).isNull();
        assertThat(GoJson.write(round)).isEqualTo(zero);
        Command empty = GoJson.read("{\"command_id\":\"c\",\"status\":\"\",\"delivery_policy\":\"\"}", Command.class);
        assertThat(empty.id()).isEqualTo("c");
        assertThat(empty.status()).isNull();
        assertThat(empty.deliveryPolicy()).isNull();
        assertThat(GoJson.write(empty)).isEqualTo(root.get("emptyCommand").asString());
        Command nulled = GoJson.read("{\"command_id\":\"c\",\"status\":null,\"delivery_policy\":null}", Command.class);
        assertThat(nulled.status()).isNull();
        assertThat(nulled.deliveryPolicy()).isNull();
        assertThat(GoJson.write(nulled)).isEqualTo(root.get("nullCommand").asString());
        String populated = root.get("populatedDelivery").asString();
        assertThat(GoJson.write(GoJson.read(populated, Delivery.class))).isEqualTo(populated);
    }

    /** A short value padded past 16 MiB is inside Go's LimitReader. byte[] and a stream must accept it too. */
    @Test
    void journalPaddingInsideCapIsAccepted() throws Exception {
        byte[] pad = journalBytes(GoJson.JOURNAL_LIMIT + 7, (byte) ' ');
        byte[] nl = journalBytes(GoJson.JOURNAL_LIMIT + 1, (byte) '\n');
        for (byte[] doc : new byte[][] {pad, nl}) {
            Object fromBytes = GoJson.strictReader().forType(Probe.class).readValue(doc);
            Object fromStream = GoJson.strictReader().forType(Probe.class).readValue(new ByteArrayInputStream(doc));
            Object fromReader = GoJson.strictReader().forType(Probe.class)
                    .readValue(new StringReader(new String(doc, StandardCharsets.UTF_8)));
            Object fromMapper = GoJson.mapper().readerFor(Probe.class).readValue(new ByteArrayInputStream(doc));
            assertThat(fromBytes).isNotNull();
            assertThat(fromStream).isNotNull();
            assertThat(fromReader).isNotNull();
            assertThat(fromMapper).isNotNull();
        }
        byte[] trailing = "{\"n\":1}{\"n\":2}".getBytes(StandardCharsets.UTF_8);
        assertThatThrownBy(() -> GoJson.strictReader().forType(Probe.class).readValue(trailing));
        assertThatThrownBy(() -> GoJson.strictReader().forType(Probe.class)
                .readValue(new ByteArrayInputStream(trailing)));
    }

    /**
     * A Reader is capped on UTF-8 bytes. A code point that straddles 16 MiB keeps its leading byte, and an emoji
     * whose UTF-16 pair is split by an 8192-char read still counts as four bytes.
     */
    @Test
    void strictReaderMatchesLimitReaderUtf8() throws Exception {
        int limit = GoJson.JOURNAL_LIMIT;
        byte[] partial = new byte[limit + 1];
        partial[0] = '{';
        partial[1] = '}';
        for (int i = 2; i < limit - 1; i++) {
            partial[i] = ' ';
        }
        partial[limit - 1] = (byte) 0xC3;
        partial[limit] = (byte) 0xA9;
        String partialText = new String(partial, StandardCharsets.UTF_8);
        assertThatThrownBy(() -> GoJson.strictReader().forType(JsonNode.class).readValue(partial));
        assertThatThrownBy(() -> GoJson.strictReader().forType(JsonNode.class)
                .readValue(new StringReader(partialText)));
        assertThat(CappedUtf8.encode(new StringReader(partialText), limit))
                .isEqualTo(Arrays.copyOf(partialText.getBytes(StandardCharsets.UTF_8), limit));

        // U+2028 is E2 80 A8. The lead byte sits at the last index inside the cap; the continuation is past it.
        byte[] partial3 = new byte[limit + 2];
        partial3[0] = '{';
        partial3[1] = '}';
        for (int i = 2; i < limit - 1; i++) {
            partial3[i] = ' ';
        }
        partial3[limit - 1] = (byte) 0xE2;
        partial3[limit] = (byte) 0x80;
        partial3[limit + 1] = (byte) 0xA8;
        String partial3Text = new String(partial3, StandardCharsets.UTF_8);
        assertThatThrownBy(() -> GoJson.strictReader().forType(JsonNode.class).readValue(partial3));
        assertThatThrownBy(() -> GoJson.strictReader().forType(JsonNode.class)
                .readValue(new StringReader(partial3Text)));
        assertThat(CappedUtf8.encode(new StringReader(partial3Text), limit))
                .isEqualTo(Arrays.copyOf(partial3Text.getBytes(StandardCharsets.UTF_8), limit));

        byte[] exact = new byte[limit];
        exact[0] = '"';
        for (int i = 1; i < 8191; i++) {
            exact[i] = 'a';
        }
        exact[8191] = (byte) 0xF0;
        exact[8192] = (byte) 0x9F;
        exact[8193] = (byte) 0x98;
        exact[8194] = (byte) 0x80;
        for (int i = 8195; i < limit - 1; i++) {
            exact[i] = 'a';
        }
        exact[limit - 1] = '"';
        String exactText = new String(exact, StandardCharsets.UTF_8);
        String expected = new String(exact, 1, exact.length - 2, StandardCharsets.UTF_8);
        JsonNode fromReader = GoJson.strictReader().forType(JsonNode.class).readValue(new StringReader(exactText));
        JsonNode fromBytes = GoJson.strictReader().forType(JsonNode.class).readValue(exact);
        assertThat(fromReader.asString()).isEqualTo(expected);
        assertThat(fromBytes.asString()).isEqualTo(expected);
    }

    @Test
    void timeMatchesGoParseAndMarshal() throws Exception {
        for (JsonNode c : fixture("time-rfc3339.json").get("cases")) {
            String input = c.get("input").asString();
            if (!c.get("parseOk").asBoolean()) {
                assertThatThrownBy(() -> GoTime.parse(input)).as(input);
                continue;
            }
            GoTime.Value v = GoTime.parse(input);
            assertThat(v.offsetSeconds()).as(input).isEqualTo(c.get("offsetSeconds").asInt());
            assertThat(v.toInstant().getEpochSecond()).as(input).isEqualTo(c.get("unix").asLong());
            assertThat(v.toInstant().getNano()).as(input).isEqualTo(c.get("nano").asInt());
            if (c.get("formatOk").asBoolean()) {
                assertThat(GoTime.format(v)).as(input).isEqualTo(c.get("formatted").asString());
            } else {
                assertThatThrownBy(() -> GoTime.format(v)).as(input);
            }
        }
    }

    @Test
    void decodeMatchesGoModes() throws Exception {
        List<String> problems = new ArrayList<>();
        for (JsonNode c : fixture("json-decode.json").get("cases")) {
            String input = decodeInput(c);
            checkMode(problems, c, "unmarshal", input, text -> GoJson.read(text, target(c)));
            checkMode(problems, c, "rest", input, text -> GoJson.restReader().forType(target(c)).readValue(text));
            checkMode(problems, c, "journal", input, text -> GoJson.strictReader().forType(target(c)).readValue(text));
        }
        assertThat(problems).isEmpty();
    }

    private static void checkMode(List<String> problems, JsonNode c, String mode, String input, Reader reader) {
        JsonNode m = c.get(mode);
        String name = c.get("name").asString() + " " + mode;
        if (!m.get("ok").asBoolean()) {
            try {
                reader.read(input);
                problems.add(name + " should fail input=" + abbreviate(input));
            } catch (Throwable ignored) {
                // Go rejects this input in this mode.
            }
            return;
        }
        Object value;
        try {
            value = reader.read(input);
        } catch (Throwable t) {
            problems.add(name + " should succeed: " + t);
            return;
        }
        if (value instanceof Probe probe && m.hasNonNull("payload")) {
            // The golden stores Go's original RawMessage bytes. Java stores the compacted form.
            String state = m.get("payload").asString();
            String got = probe.payload();
            if ("absent".equals(state)) {
                if (got != null) {
                    problems.add(name + " payload want absent got " + abbreviate(got));
                }
            } else {
                String wantPayload;
                try {
                    wantPayload = GoJson.compact(state);
                } catch (RuntimeException e) {
                    problems.add(name + " payload compact failed: " + e.getMessage());
                    wantPayload = null;
                }
                if (wantPayload != null && !wantPayload.equals(got)) {
                    problems.add(name + " payload\n want " + abbreviate(wantPayload) + "\n got  "
                            + (got == null ? "null" : abbreviate(got)));
                }
            }
        }
        if (c.hasNonNull("spec") && c.get("spec").asString().startsWith("nest-payload:")) {
            int n = Integer.parseInt(c.get("spec").asString().substring("nest-payload:".length()));
            String want = "[".repeat(n) + "]".repeat(n);
            String got = ((Probe) value).payload();
            if (!want.equals(got)) {
                problems.add(name + " payload length " + (got == null ? "null" : got.length()) + " want " + want.length());
            }
            return;
        }
        if (m.hasNonNull("value")) {
            String got = GoJson.write(value);
            String want = m.get("value").asString();
            if (!want.equals(got)) {
                problems.add(name + " value\n want " + want + "\n got  " + got);
            }
        }
    }

    private static Class<?> target(JsonNode c) {
        JsonNode spec = c.get("spec");
        if (spec != null && spec.asString().startsWith("json-string:")) {
            return String.class;
        }
        return Probe.class;
    }

    private static byte[] compactInput(JsonNode c) {
        if (c.hasNonNull("spec")) {
            int n = Integer.parseInt(c.get("spec").asString().substring("nest:".length()));
            byte[] b = new byte[n * 2];
            for (int i = 0; i < n; i++) {
                b[i] = '[';
                b[b.length - 1 - i] = ']';
            }
            return b;
        }
        if (c.hasNonNull("inputB64")) {
            return Base64.getDecoder().decode(c.get("inputB64").asString());
        }
        JsonNode input = c.get("input");
        if (input == null || input.isNull()) {
            return new byte[0];
        }
        return input.asString().getBytes(StandardCharsets.UTF_8);
    }

    private static String abbreviate(String input) {
        if (input.length() <= 80) {
            return input;
        }
        return input.substring(0, 40) + "...(" + input.length() + ")";
    }

    private static String decodeInput(JsonNode c) {
        JsonNode spec = c.get("spec");
        if (spec == null || spec.isNull()) {
            return c.get("input").asString();
        }
        String s = spec.asString();
        if (s.startsWith("json-string:")) {
            int n = Integer.parseInt(s.substring("json-string:".length()));
            char[] chars = new char[n];
            chars[0] = '"';
            for (int i = 1; i < n - 1; i++) {
                chars[i] = 'a';
            }
            chars[n - 1] = '"';
            return new String(chars);
        }
        if (s.startsWith("nest-payload:")) {
            int n = Integer.parseInt(s.substring("nest-payload:".length()));
            return "{\"payload\":" + "[".repeat(n) + "]".repeat(n) + "}";
        }
        if (s.equals("journal-pad")) {
            return new String(journalBytes(GoJson.JOURNAL_LIMIT + 7, (byte) ' '), StandardCharsets.UTF_8);
        }
        if (s.equals("journal-nl")) {
            return new String(journalBytes(GoJson.JOURNAL_LIMIT + 1, (byte) '\n'), StandardCharsets.UTF_8);
        }
        throw new IllegalStateException("unknown spec " + s);
    }

    /** {@code {}} then spaces, with {@code last} written at the final index. Matches {@code padded} in wp3gen. */
    private static byte[] journalBytes(int length, byte last) {
        byte[] b = new byte[length];
        b[0] = '{';
        b[1] = '}';
        for (int i = 2; i < length; i++) {
            b[i] = ' ';
        }
        b[length - 1] = last;
        return b;
    }

    private static JsonNode fixture(String name) throws Exception {
        try (InputStream in = GoGoldenTest.class.getResourceAsStream("/go-fixtures/" + name)) {
            assertThat(in).as(name).isNotNull();
            return PLAIN.readTree(in.readAllBytes());
        }
    }

    @FunctionalInterface
    private interface Reader {
        Object read(String text);
    }

    /** Same shape and order as {@code probe} in {@code wp3gen.go.txt}. */
    @JsonPropertyOrder({"schema_version", "type", "device_id", "token", "payload", "expires_at", "n"})
    record Probe(
            @JsonProperty("schema_version") int schemaVersion,
            @JsonProperty("type") String type,
            @JsonProperty("device_id") String deviceId,
            @JsonProperty("token") String token,
            @JsonProperty("payload") @JsonSerialize(using = RawJson.Serializer.class)
                    @JsonDeserialize(using = RawJson.Deserializer.class) String payload,
            @JsonProperty("expires_at") GoTime.Value expiresAt,
            @JsonProperty("n") int n) {

        Probe {
            type = type == null ? "" : type;
            deviceId = deviceId == null ? "" : deviceId;
            token = token == null ? "" : token;
            expiresAt = expiresAt == null ? GoTime.ZERO : expiresAt;
        }
    }
}
