package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;

/**
 * The case and print tables the Origin check uses are Go's (unicodegen, go1.26, Unicode 15.0.0): the main resource
 * must equal the generator output byte for byte. Spot checks pin the orbits the review named.
 */
class GoUnicodeTablesTest {

    @Test
    void mainResourceEqualsTheGoGeneratorOutput() throws Exception {
        byte[] golden = Files.readAllBytes(Path.of("src", "test", "resources", "go-fixtures", "go-unicode.txt"));
        byte[] main = Files.readAllBytes(
                Path.of("src", "main", "resources", "dev", "fleetrelay", "gateway", "ws", "go-unicode.txt"));
        assertArrayEquals(golden, main);
        assertTrue(new String(main, StandardCharsets.US_ASCII).startsWith("# unicode.Version 15.0.0\n"));
    }

    private static byte[] b(String s) {
        return s.getBytes(StandardCharsets.UTF_8);
    }

    @Test
    void equalFoldWalksGosSimpleFoldOrbits() {
        assertTrue(GoText.equalFold(b("gw.teſt"), b("gw.test")));
        assertTrue(GoText.equalFold(b("k.test"), b("K.test")));
        assertTrue(GoText.equalFold(b("Σ"), b("ς")));
        assertFalse(GoText.equalFold(b("i.test"), b("ı.test")), "dotless i is not in i's orbit");
        assertFalse(GoText.equalFold(b("i.test"), b("İ.test")), "dotted I is not in i's orbit");
        assertFalse(GoText.equalFold(b("I.TEST"), b("ı.test")));
        assertEquals(0xA7CB, GoText.toLowerRune(0xA7CB), "U+A7CB is not a cased letter in Unicode 15");
        assertFalse(GoText.isPrint(0xA7CB));
        assertTrue(GoText.isPrint(0xE9));
        assertFalse(GoText.isPrint(0xA0));
    }
}
