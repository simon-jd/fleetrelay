package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.model.CommandStatus;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class CommandTransitionMatrixTest {
    private static final List<String> NAMES = List.of("REJECTED", "ACCEPTED", "PENDING_TRANSPORT", "DISPATCHED",
            "SUCCEEDED", "FAILED", "ACK_TIMEOUT", "EXPIRED", "CANCELLED");
    private static final List<String> EXPECTED = List.of("000000000", "101000000", "000100011", "000011100",
            "000000000", "000000000", "000011000", "000000000", "000000000");

    @Test
    void goAndJavaFollowEveryEdge(@TempDir Path output) throws Exception {
        assertThat(CommandStatus.values()).extracting(CommandStatus::name)
                .containsExactlyInAnyOrderElementsOf(NAMES);
        List<String> go = goMatrix(output);
        assertThat(go).hasSize(NAMES.size() + 1);
        assertThat(go.getFirst()).isEqualTo(String.join(" ", NAMES));
        for (int row = 0; row < NAMES.size(); row++) {
            CommandStatus from = CommandStatus.valueOf(NAMES.get(row));
            String[] fields = go.get(row + 1).split(" ", -1);
            assertThat(fields).hasSize(2);
            assertThat(fields[0]).isEqualTo(from.name());
            assertThat(fields[1]).matches("[01]{9}");
            for (int column = 0; column < NAMES.size(); column++) {
                CommandStatus to = CommandStatus.valueOf(NAMES.get(column));
                boolean expected = EXPECTED.get(row).charAt(column) == '1';
                assertThat(fields[1].charAt(column) == '1').as("Go %s -> %s", from, to).isEqualTo(expected);
                assertThat(CommandStatus.canTransition(from, to)).as("Java %s -> %s", from, to).isEqualTo(expected);
            }
        }
    }

    private static List<String> goMatrix(Path output) throws Exception {
        Path build = Files.createDirectories(DecodeReplay.repoRoot().resolve("build"));
        Path work = Files.createTempDirectory(build, "_transitionmatrix-");
        Path main = work.resolve("main.go");
        Path matrix = output.resolve("matrix.txt");
        Path errors = output.resolve("go.log");
        try {
            Files.copy(ControlHttpContractTest.FIXTURES.resolve("transitionmatrix.go.txt"), main);
            Process process = new ProcessBuilder("go", "run", ".").directory(work.toFile())
                    .redirectOutput(matrix.toFile()).redirectError(errors.toFile()).start();
            try {
                assertThat(process.waitFor(10, TimeUnit.MINUTES)).as("Go transition matrix finished").isTrue();
                assertThat(process.exitValue()).as("Go transition matrix: %s", Files.readString(errors)).isZero();
            } finally {
                if (process.isAlive()) {
                    process.descendants().forEach(ProcessHandle::destroyForcibly);
                    process.destroyForcibly().waitFor();
                }
            }
            return Files.readAllLines(matrix);
        } finally {
            Files.deleteIfExists(main);
            Files.delete(work);
        }
    }
}
