package dev.fleetrelay.core.json;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import tools.jackson.core.JacksonException;
import tools.jackson.core.JsonParser;
import tools.jackson.core.ObjectReadContext;
import tools.jackson.core.TokenStreamFactory;

/** Unit checks of {@link GoInput}; the Go-generated table is {@link GoEncodingGateTest}. */
class GoInputTest {

    /** A JSON backslash-u escape prefix, spelled so the source holds no unicode escape. */
    private static final String U = "\\" + "u";
    private static final char BOM_CHAR = (char) 0xFEFF;

    @TempDir
    Path tmp;

    @Test
    void wellFormedInputIsPassedOnWithoutACopy() {
        byte[] doc = "{\"s\":\"é\"} ".getBytes(UTF_8);
        for (GoInput.Mode mode : new GoInput.Mode[] {GoInput.Mode.UNMARSHAL, GoInput.Mode.JOURNAL}) {
            GoInput.Gated g = GoInput.gate(doc, 0, doc.length, mode);
            assertThat(g.source()).isSameAs(doc);
            assertThat(g.parse()).isSameAs(doc);
            assertThat(g.length()).isEqualTo(doc.length);
        }
    }

    @Test
    void decodeModeKeepsOnlyTheFirstValue() {
        assertThat(gated("12x", GoInput.Mode.DECODE)).isEqualTo("12");
        assertThat(gated(" {\"a\":[1]} ]", GoInput.Mode.DECODE)).isEqualTo(" {\"a\":[1]}");
        assertThat(gated("\"a\"\"b\"", GoInput.Mode.DECODE)).isEqualTo("\"a\"");
        assertThat(gated("12x", GoInput.Mode.UNMARSHAL)).isEqualTo("12x");
        assertThat(gated("{} x", GoInput.Mode.JOURNAL)).isEqualTo("{} x");
    }

    @Test
    void illFormedBytesBecomeOneReplacementEach() {
        byte[] doc = {'{', '"', 's', '"', ':', '"', (byte) 0xE2, (byte) 0x82, '"', '}', ' ', (byte) 0xFF};
        GoInput.Gated unmarshal = GoInput.gate(doc, 0, doc.length, GoInput.Mode.UNMARSHAL);
        String fffd = String.valueOf((char) 0xFFFD);
        assertThat(new String(unmarshal.source(), 0, unmarshal.length(), UTF_8))
                .isEqualTo("{\"s\":\"" + fffd + fffd + "\"} " + fffd);
        GoInput.Gated decode = GoInput.gate(doc, 0, doc.length, GoInput.Mode.DECODE);
        assertThat(new String(decode.source(), 0, decode.length(), UTF_8)).isEqualTo("{\"s\":\"" + fffd + fffd + "\"}");
    }

    @Test
    void onlyUnpairedSurrogateEscapesAreRewrittenAndOnlyInTheParserCopy() {
        String doc = "{\"" + U + "dfff\":\"" + U + "d800" + U + "d83d" + U + "de00\\" + "\\" + U.substring(1) + "d800\"}";
        byte[] in = doc.getBytes(UTF_8);
        GoInput.Gated g = GoInput.gate(in, 0, in.length, GoInput.Mode.UNMARSHAL);
        assertThat(new String(g.source(), UTF_8)).isEqualTo(doc);
        String want = "{\"" + U + "FFFD\":\"" + U + "FFFD" + U + "d83d" + U + "de00\\" + "\\" + U.substring(1) + "d800\"}";
        assertThat(new String(g.parse(), UTF_8)).isEqualTo(want);
        assertThat(g.parse()).hasSameSizeAs(g.source());

        for (GoInput.Mode mode : GoInput.Mode.values()) {
            GoInput.Gated other = GoInput.gate(in, 0, in.length, mode);
            assertThat(new String(other.source(), UTF_8)).as("%s source", mode).isEqualTo(doc);
            assertThat(new String(other.parse(), UTF_8)).as("%s parse", mode).isEqualTo(want);
        }
    }

    /** strictReader too (P2-11 amendment B1): a lone surrogate escape in a name or a value is Go's U+FFFD. */
    @Test
    void everyReaderDecodesLoneSurrogateEscapesInNamesAndValuesAsReplacement() throws Exception {
        String doc = "{\"k" + U + "d800\":\"" + U + "dfff" + U + "d83d" + U + "de00\"}";
        String fffd = String.valueOf((char) 0xFFFD);
        Map<String, String> want = Map.of("k" + fffd, fffd + new String(Character.toChars(0x1F600)));
        assertThat(GoJson.strictReader().forType(Map.class).<Map<String, String>>readValue(doc)).isEqualTo(want);
        assertThat(GoJson.restReader().forType(Map.class).<Map<String, String>>readValue(doc)).isEqualTo(want);
        assertThat(GoJson.mapper().readValue(doc, Map.class)).isEqualTo(want);
    }

    @Test
    void rewriteStopsAtTheFirstValue() {
        String doc = "\"" + U + "d800\" \"" + U + "d800\"";
        byte[] in = doc.getBytes(UTF_8);
        GoInput.Gated g = GoInput.gate(in, 0, in.length, GoInput.Mode.UNMARSHAL);
        assertThat(new String(g.parse(), UTF_8)).isEqualTo("\"" + U + "FFFD\" \"" + U + "d800\"");
    }

    @Test
    void noValueIsRejectedWithGosText() {
        assertThatThrownBy(() -> GoInput.gate(new byte[0], 0, 0, GoInput.Mode.UNMARSHAL))
                .isInstanceOf(GoInput.Rejected.class).hasMessage("unexpected end of JSON input");
        assertThatThrownBy(() -> GoInput.gate(bytes(" \t\r\n"), 0, 4, GoInput.Mode.DECODE))
                .isInstanceOf(GoInput.Rejected.class).hasMessage("EOF");
        assertThatThrownBy(() -> GoInput.gate(bytes("  "), 0, 2, GoInput.Mode.JOURNAL))
                .isInstanceOf(GoInput.Rejected.class).hasMessage("EOF");
        // Jackson's readTree would return a missing node; Go fails.
        assertThatThrownBy(() -> GoJson.mapper().readTree("")).isInstanceOf(GoInput.Rejected.class);
        assertThatThrownBy(() -> GoJson.restReader().readTree(new byte[0])).isInstanceOf(GoInput.Rejected.class);
        assertThatThrownBy(() -> GoJson.strictReader().readTree(" \n")).isInstanceOf(GoInput.Rejected.class);
        assertThatThrownBy(() -> GoJson.read(" ", Map.class)).isInstanceOf(GoInput.Rejected.class);
    }

    @Test
    void copiedFactoryKeepsTheGateAndRebuildIsRefused() {
        TokenStreamFactory copy = GoJson.mapper().tokenStreamFactory().copy();
        byte[] bom = {(byte) 0xEF, (byte) 0xBB, (byte) 0xBF, '{', '}'};
        assertThatThrownBy(() -> copy.createParser(bom)).isInstanceOf(GoInput.Rejected.class);
        assertThatThrownBy(() -> ((tools.jackson.core.json.JsonFactory) GoJson.mapper().tokenStreamFactory()).rebuild())
                .isInstanceOf(UnsupportedOperationException.class);
    }

    @Test
    void truncatedValueUsesTheEntryPointsText() {
        assertThatThrownBy(() -> GoInput.gate(bytes("{\"a\":1"), 0, 6, GoInput.Mode.UNMARSHAL))
                .isInstanceOf(GoInput.Rejected.class).hasMessage("unexpected end of JSON input");
        assertThatThrownBy(() -> GoInput.gate(bytes("{\"a\":1"), 0, 6, GoInput.Mode.DECODE))
                .isInstanceOf(GoInput.Rejected.class).hasMessage("unexpected EOF");
        assertThatThrownBy(() -> GoInput.gate(bytes("tru"), 0, 3, GoInput.Mode.UNMARSHAL))
                .hasMessage("invalid character ' ' in literal true (expecting 'e')");
    }

    @Test
    void textEntryPointsGateTheirUtf8() throws Exception {
        String bomText = BOM_CHAR + "{}";
        assertThatThrownBy(() -> GoJson.read(bomText, Map.class)).isInstanceOf(GoInput.Rejected.class)
                .hasMessage("invalid character 'ï' looking for beginning of value");
        try (JsonParser p = parserOrNull(() -> GoJson.mapper().createParser(bomText.toCharArray()))) {
            assertThat(p).as("char[] entry point").isNull();
        }
        // String.getBytes(UTF_8) writes an unpaired surrogate char as '?'.
        String lone = "\"a" + (char) 0xD800 + "b\"";
        assertThat(GoJson.read(lone, String.class)).isEqualTo("a?b");
        assertThat(GoJson.strictReader().forType(String.class).readValue(new java.io.StringReader(lone)).toString())
                .isEqualTo("a?b");
    }

    @Test
    void fileAndDataInputEntryPointsAreGated() throws Exception {
        Path bom = Files.write(tmp.resolve("bom.json"), new byte[] {(byte) 0xEF, (byte) 0xBB, (byte) 0xBF, '{', '}'});
        File file = bom.toFile();
        assertThatThrownBy(() -> GoJson.strictReader().forType(Map.class).readValue(file))
                .isInstanceOf(GoInput.Rejected.class);
        assertThatThrownBy(() -> GoJson.mapper().readValue(bom, Map.class)).isInstanceOf(GoInput.Rejected.class);
        ByteArrayOutputStream utf16 = new ByteArrayOutputStream();
        utf16.writeBytes(new byte[] {'{', 0, '}', 0});
        java.io.DataInput in = new java.io.DataInputStream(new java.io.ByteArrayInputStream(utf16.toByteArray()));
        assertThatThrownBy(() -> GoJson.mapper().readerFor(Map.class).readValue(in))
                .isInstanceOf(GoInput.Rejected.class)
                .hasMessage("invalid character '\\x00' looking for beginning of object key string");
    }

    @Test
    void nonBlockingParsersAreRefused() {
        TokenStreamFactory f = GoJson.mapper().tokenStreamFactory();
        assertThatThrownBy(() -> f.createNonBlockingByteArrayParser(ObjectReadContext.empty()))
                .isInstanceOf(UnsupportedOperationException.class);
        assertThatThrownBy(() -> f.createNonBlockingByteBufferParser(ObjectReadContext.empty()))
                .isInstanceOf(UnsupportedOperationException.class);
    }

    @Test
    void nestingLimitIsGosInsideTheGate() {
        String ok = "[".repeat(GoJson.MAX_NESTING) + "]".repeat(GoJson.MAX_NESTING);
        assertThat(GoJson.mapper().readTree(ok).isArray()).isTrue();
        String deep = "[".repeat(GoJson.MAX_NESTING + 1) + "]".repeat(GoJson.MAX_NESTING + 1);
        assertThatThrownBy(() -> GoJson.read(deep, Object.class)).isInstanceOf(GoInput.Rejected.class)
                .hasMessage("invalid character '[' exceeded max depth");
    }

    /** Review R0-1: a RawMessage that would keep ill-formed bytes is refused; nothing else is. */
    @Test
    void rawMessageSpanningAnIllFormedByteIsRefusedAndOnlyThen() throws Exception {
        String fffd = String.valueOf((char) 0xFFFD);
        byte[] inRaw = cat(bytes("{\"raw\":\"a"), new byte[] {(byte) 0xFF}, bytes("b\"}"));
        byte[] inRawObject = cat(bytes("{\"raw\":{\"k"), new byte[] {(byte) 0xC0, (byte) 0xB2}, bytes("\":1}}"));
        for (byte[] doc : new byte[][] {inRaw, inRawObject}) {
            assertThatThrownBy(() -> GoJson.mapper().readValue(doc, GoEncodingGateTest.EncodingProbe.class))
                    .isInstanceOf(JacksonException.class)
                    .hasMessageContaining("json.RawMessage holds ill-formed UTF-8");
            assertThatThrownBy(() -> GoJson.restReader().forType(GoEncodingGateTest.EncodingProbe.class).readValue(doc))
                    .isInstanceOf(JacksonException.class);
            assertThatThrownBy(() -> GoJson.strictReader().forType(GoEncodingGateTest.EncodingProbe.class).readValue(doc))
                    .isInstanceOf(JacksonException.class);
        }
        // An ill-formed byte outside the raw value, and a genuine U+FFFD inside it (EF BF BD, kept by Go too).
        byte[] outside = cat(bytes("{\"s\":\""), new byte[] {(byte) 0xFF}, bytes("\",\"raw\":\"ok"),
                new byte[] {(byte) 0xEF, (byte) 0xBF, (byte) 0xBD}, bytes("\"}"));
        GoEncodingGateTest.EncodingProbe p = GoJson.mapper().readValue(outside, GoEncodingGateTest.EncodingProbe.class);
        assertThat(p.s()).isEqualTo(fffd);
        assertThat(p.raw()).isEqualTo("\"ok" + fffd + "\"");
        // A typed string field still decodes like Go's unquote.
        assertThat(GoJson.read(new String(bytes("{\"s\":\"x\"}"), UTF_8), GoEncodingGateTest.EncodingProbe.class).s())
                .isEqualTo("x");
    }

    /**
     * Review V2-1: substituted positions are in sanitized coordinates. Each ill-formed byte before a raw value grows
     * the sanitized text by two bytes, so input and sanitized indices of a later raw value differ.
     */
    @Test
    void rawMessageCheckUsesSanitizedOffsetsAfterEarlierSubstitutions() throws Exception {
        String fffd = String.valueOf((char) 0xFFFD);
        byte[] ff = {(byte) 0xFF};
        // Eight substitutions before the raw value, then an ill-formed byte inside it: refused by every reader.
        byte[] refused = cat(bytes("{\"s\":\""), repeat(ff, 8), bytes("\",\"raw\":\"a"), ff, bytes("\"}"));
        assertThatThrownBy(() -> GoJson.mapper().readValue(refused, GoEncodingGateTest.EncodingProbe.class))
                .isInstanceOf(JacksonException.class).hasMessageContaining("json.RawMessage holds ill-formed UTF-8");
        assertThatThrownBy(() -> GoJson.restReader().forType(GoEncodingGateTest.EncodingProbe.class).readValue(refused))
                .isInstanceOf(JacksonException.class).hasMessageContaining("json.RawMessage holds ill-formed UTF-8");
        assertThatThrownBy(() -> GoJson.strictReader().forType(GoEncodingGateTest.EncodingProbe.class)
                .readValue(refused)).isInstanceOf(JacksonException.class)
                .hasMessageContaining("json.RawMessage holds ill-formed UTF-8");
        // Seven substitutions before a clean raw value and one after it. The later byte's input index lies inside the
        // raw value's sanitized range, so a check in input coordinates would refuse here (and accept above).
        int before = 7;
        byte[] head = cat(bytes("{\"s\":\""), repeat(ff, before), bytes("\",\"raw\":"));
        byte[] accepted = cat(head, bytes("\"ok\",\"m\":{\"k\":\""), ff, bytes("\"}}"));
        int rawStart = head.length;
        int lateInput = accepted.length - 4;
        assertThat(lateInput).as("the late byte's input index inside the raw value's sanitized range")
                .isBetween(rawStart + 2 * before, rawStart + 2 * before + 3);
        String want = "{\"s\":\"" + fffd.repeat(before) + "\",\"n\":0,\"l\":null,\"m\":{\"k\":\"" + fffd
                + "\"},\"raw\":\"ok\"}";
        assertThat(GoJson.write(GoJson.mapper().readValue(accepted, GoEncodingGateTest.EncodingProbe.class)))
                .isEqualTo(want);
        assertThat(GoJson.write(GoJson.restReader().forType(GoEncodingGateTest.EncodingProbe.class)
                .readValue(accepted))).isEqualTo(want);
        assertThat(GoJson.write(GoJson.strictReader().forType(GoEncodingGateTest.EncodingProbe.class)
                .readValue(accepted))).isEqualTo(want);
    }

    /**
     * Review V2-2: the check runs on every RawMessage occurrence. A duplicate key whose earlier value held
     * ill-formed bytes is refused although Go keeps only the last, clean value (fail closed, within B7).
     */
    @Test
    void duplicateRawKeyIsCheckedAtEveryOccurrence() {
        byte[] doc = cat(bytes("{\"raw\":\""), new byte[] {(byte) 0xFF}, bytes("\",\"raw\":\"ok\"}"));
        assertThatThrownBy(() -> GoJson.mapper().readValue(doc, GoEncodingGateTest.EncodingProbe.class))
                .isInstanceOf(JacksonException.class).hasMessageContaining("json.RawMessage holds ill-formed UTF-8");
    }

    private static byte[] repeat(byte[] part, int times) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (int i = 0; i < times; i++) {
            out.writeBytes(part);
        }
        return out.toByteArray();
    }

    @Test
    void substitutedPositionsAreSearchedByRange() {
        GoInput.Substituted s = new GoInput.Substituted(new byte[20], 20, new int[] {3, 10},
                tools.jackson.core.ErrorReportConfiguration.defaults());
        assertThat(s.anyIn(0, 3)).isFalse();
        assertThat(s.anyIn(0, 4)).isTrue();
        assertThat(s.anyIn(3, 4)).isTrue();
        assertThat(s.anyIn(4, 10)).isFalse();
        assertThat(s.anyIn(4, 11)).isTrue();
        assertThat(s.anyIn(11, 20)).isFalse();
        assertThat(s.anyIn(3, 3)).isFalse();
    }

    /** Review R0-2: text input names are not capped at 50,000 UTF-8 bytes for the mapper and REST reader. */
    @Test
    void longNamesFollowEachReadersLimit() throws Exception {
        String eacute = String.valueOf((char) 0xE9);
        String key = eacute.repeat(25_001); // 50,002 UTF-8 bytes
        String doc = "{\"" + key + "\":\"v\"}";
        assertThat(GoJson.read(doc, Map.class)).containsKey(key);
        assertThat(GoJson.restReader().forType(Map.class).<Map<String, String>>readValue(doc)).containsKey(key);
        byte[] ascii = bytes("{\"" + "k".repeat(60_000) + "\":1}");
        assertThat(GoJson.mapper().readValue(ascii, Map.class)).hasSize(1);
        // The journal keeps Jackson's 50,000-byte limit, a P2-8 pinned fail-closed deviation.
        assertThatThrownBy(() -> GoJson.strictReader().forType(Map.class).readValue(doc))
                .isInstanceOf(JacksonException.class).hasMessageContaining("Name length");
    }

    /** Review R0-3: bad arguments keep Jackson's own checks, not a Go text or an index exception. */
    @Test
    void badArgumentsAreJacksonErrors() {
        TokenStreamFactory f = GoJson.mapper().tokenStreamFactory();
        ObjectReadContext ctx = ObjectReadContext.empty();
        assertThatThrownBy(() -> f.createParser(ctx, new byte[2], 1, 5)).isInstanceOf(JacksonException.class)
                .isNotInstanceOf(GoInput.Rejected.class);
        assertThatThrownBy(() -> f.createParser(ctx, (byte[]) null, 0, 0)).isInstanceOf(JacksonException.class)
                .isNotInstanceOf(GoInput.Rejected.class);
        assertThatThrownBy(() -> f.createParser(ctx, (byte[]) null)).isInstanceOf(JacksonException.class)
                .isNotInstanceOf(GoInput.Rejected.class);
        assertThatThrownBy(() -> f.createParser(ctx, new char[2], 1, 5)).isInstanceOf(JacksonException.class)
                .isNotInstanceOf(GoInput.Rejected.class);
    }

    private static byte[] cat(byte[]... parts) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (byte[] part : parts) {
            out.writeBytes(part);
        }
        return out.toByteArray();
    }

    @Test
    void rejectionIsAJacksonException() {
        assertThat(new GoInput.Rejected("x")).isInstanceOf(JacksonException.class);
        assertThat(new GoInput.Rejected("x").getOriginalMessage()).isEqualTo("x");
    }

    private static String gated(String text, GoInput.Mode mode) {
        byte[] in = bytes(text);
        GoInput.Gated g = GoInput.gate(in, 0, in.length, mode);
        return new String(g.parse(), 0, g.length(), UTF_8);
    }

    private static byte[] bytes(String s) {
        return s.getBytes(UTF_8);
    }

    private static JsonParser parserOrNull(java.util.function.Supplier<JsonParser> create) {
        try {
            return create.get();
        } catch (GoInput.Rejected e) {
            return null;
        }
    }
}
