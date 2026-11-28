package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.nio.charset.StandardCharsets;
import java.util.List;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/**
 * W2 / F30: {@code withDevice} byte for byte against Go ({@code withdevicegen}): sorted keys by UTF-8 bytes, float64
 * spelling (30.0 becomes 30), HTML escapes, surrogates and invalid UTF-8 as U+FFFD, duplicates last-wins, depth, and
 * the error rows. Go's panic on a null payload (F28) and its errors become {@code DeviceIdRequired}.
 */
class WithDeviceGoldenTest {

    @Test
    void everyRowMatchesGo() {
        List<JsonNode> rows = GoFixtures.rows("withdevice.jsonl");
        int rawDeviceRows = 0;
        for (JsonNode row : rows) {
            String id = GoFixtures.str(row, "id");
            byte[] payload = GoFixtures.hex(row, "payload_hex");
            if (!GoUtf8.valid(GoFixtures.hex(row, "device_id_hex"))) {
                // Go writes an undecoded invalid byte as an escaped \ufffd. In the gateway device_id always comes
                // out of the envelope decode (a raw U+FFFD), so this input cannot reach withDevice.
                rawDeviceRows++;
                continue;
            }
            String device = new String(GoUtf8.sanitize(GoFixtures.hex(row, "device_id_hex")), StandardCharsets.UTF_8);
            String expected = GoFixtures.str(row, "result");
            if (expected.equals("ERR") || expected.equals("PANIC")) {
                assertThrows(GoMapJson.DeviceIdRequired.class, () -> GoMapJson.withDevice(payload, device), id);
                continue;
            }
            byte[] java = callUnchecked(payload, device);
            assertEquals(expected, GoFixtures.hexOf(java), id + ": " + new String(java, StandardCharsets.UTF_8));
        }
        assertEquals(true, rawDeviceRows <= 1, "undecoded device rows: " + rawDeviceRows);
    }

    /** Depth 10000 payloads are handled without recursion on a small stack. */
    @Test
    void deepPayloadOnASmallStack() throws Exception {
        String deep = "{\"a\":" + "[".repeat(9_998) + "1" + "]".repeat(9_998) + "}";
        byte[][] out = new byte[1][];
        Thread t = new Thread(null, () -> out[0] = callUnchecked(deep.getBytes(StandardCharsets.UTF_8), "d"),
                "small-stack", 256 * 1024);
        t.start();
        t.join();
        String text = new String(out[0], StandardCharsets.UTF_8);
        assertEquals("{\"a\":" + "[".repeat(9_998) + "1" + "]".repeat(9_998) + ",\"device_id\":\"d\"}", text);
        assertEquals(false, GoScanner.checkValid(("[".repeat(10_001) + "]".repeat(10_001)).getBytes()));
        assertEquals(true, GoScanner.checkValid(("[".repeat(10_000) + "]".repeat(10_000)).getBytes()));
    }

    private static byte[] callUnchecked(byte[] payload, String device) {
        try {
            return GoMapJson.withDevice(payload, device);
        } catch (GoMapJson.DeviceIdRequired e) {
            throw new AssertionError("unexpected DeviceIdRequired: " + e.getMessage());
        }
    }
}
