package dev.fleetrelay.testsupport;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;

/** Repository root: the directory that contains {@code go.mod} and {@code tests/integration/compose.yml}. */
final class Worktree {

    private Worktree() {
    }

    static Path root() {
        return rootFrom(Path.of("").toAbsolutePath().normalize());
    }

    static Path rootFrom(Path start) {
        Path cursor = start.toAbsolutePath().normalize();
        while (cursor != null) {
            if (Files.isRegularFile(cursor.resolve("go.mod"))
                    && Files.isRegularFile(cursor.resolve("tests/integration/compose.yml"))) {
                return cursor;
            }
            cursor = cursor.getParent();
        }
        throw new IllegalStateException("repository root not found from " + start);
    }

    static String read(Path file) {
        try {
            return Files.readString(file);
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }
}
