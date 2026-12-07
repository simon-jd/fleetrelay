package dev.fleetrelay.benchmarks;

import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * The committed inputs under {@code src/main/resources/fixtures/}. Where each file comes from is in that directory's
 * README.md. Files are read as UTF-8 bytes exactly as committed: no trailing newline is added or removed.
 */
public final class Fixtures {

    /** The payload shapes every Struct and fingerprint benchmark takes, in {@code shapes.tsv} order. */
    public static final String[] SHAPES = {"small", "typical", "64k", "nested", "unicode", "numbers"};

    private Fixtures() {}

    public static byte[] bytes(String name) {
        try (InputStream in = Fixtures.class.getResourceAsStream("/fixtures/" + name)) {
            if (in == null) {
                throw new IllegalStateException("missing fixture " + name);
            }
            return in.readAllBytes();
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    public static String text(String name) {
        return new String(bytes(name), StandardCharsets.UTF_8);
    }

    /** The compact JSON of one payload shape ({@code payload-<shape>.json}). */
    public static String payload(String shape) {
        return text("payload-" + shape + ".json");
    }

    /** Tab-separated rows; empty lines are skipped, trailing empty columns are kept. */
    public static List<String[]> tsv(String name) {
        List<String[]> rows = new ArrayList<>();
        for (String line : text(name).split("\n", -1)) {
            if (!line.isEmpty()) {
                rows.add(line.split("\t", -1));
            }
        }
        return rows;
    }

    /** The {@code shapes.tsv} row of {@code shape}: name, UTF-8 byte count, top-level member count. */
    public static String[] shape(String shape) {
        List<String[]> rows = tsv("shapes.tsv");
        for (String[] row : rows.subList(1, rows.size())) {
            if (row[0].equals(shape)) {
                return row;
            }
        }
        throw new IllegalStateException("unknown payload shape " + shape);
    }
}
