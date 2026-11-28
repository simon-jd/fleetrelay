package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.core.json.GoJson;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import tools.jackson.databind.JsonNode;

/** Reads the Go golden JSON Lines files written by the go-fixtures generators. */
final class GoFixtures {

    private GoFixtures() {}

    static List<JsonNode> rows(String name) {
        Path path = Path.of("src", "test", "resources", "go-fixtures", name);
        try {
            List<JsonNode> out = new ArrayList<>();
            for (String line : Files.readAllLines(path, StandardCharsets.UTF_8)) {
                if (!line.isBlank()) {
                    out.add(GoJson.mapper().readTree(line));
                }
            }
            if (out.isEmpty()) {
                throw new IllegalStateException("no rows in " + path);
            }
            return out;
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    static byte[] hex(JsonNode row, String field) {
        return HexFormat.of().parseHex(row.get(field).asString());
    }

    static String text(JsonNode row, String field) {
        return new String(hex(row, field), StandardCharsets.UTF_8);
    }

    static String str(JsonNode row, String field) {
        return row.get(field).asString();
    }

    static String hexOf(byte[] b) {
        return HexFormat.of().formatHex(b);
    }
}
