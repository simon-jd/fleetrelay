package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;

/**
 * Runs the Python tests of the checker ({@code check/test_checker.py}) and of the self-test runner and evidence
 * check ({@code selftest/tests/}) inside the module's verify, so a change that breaks the self-saturation, count or
 * evidence rules fails the build. Same commands as the package doc gives. Needs {@code python3} 3.11 or later.
 */
class PythonChecksTest {

    private static final Path MODULE = Path.of("").toAbsolutePath();

    private static void unittest(Path dir, String... modules) throws IOException, InterruptedException {
        assertThat(dir.resolve(modules[0] + ".py")).as("run from the loadgen module directory").isRegularFile();
        List<String> command = new ArrayList<>(List.of("python3", "-B", "-m", "unittest"));
        command.addAll(List.of(modules));
        Path log = Files.createTempFile("loadgen-python-", ".log");
        try {
            Process process = new ProcessBuilder(command)
                    .directory(dir.toFile())
                    .redirectErrorStream(true)
                    .redirectOutput(log.toFile())
                    .start();
            boolean finished = process.waitFor(5, TimeUnit.MINUTES);
            if (!finished) {
                process.destroyForcibly();
            }
            String output = Files.readString(log, StandardCharsets.UTF_8);
            assertThat(finished).as("python3 -m unittest finished within 5 minutes:%n%s", output).isTrue();
            assertThat(process.exitValue()).as("python3 -m unittest %s:%n%s", String.join(" ", modules), output)
                    .isZero();
            assertThat(output).contains("OK");
        } finally {
            Files.deleteIfExists(log);
        }
    }

    @Test
    void checkerTests() throws Exception {
        unittest(MODULE.resolve("check"), "test_checker");
    }

    @Test
    void selfTestRunnerAndEvidenceTests() throws Exception {
        unittest(MODULE.resolve("selftest").resolve("tests"), "test_runner", "test_evidence", "test_signature");
    }

    @Test
    void p416RunnerOptionTests() throws Exception {
        unittest(MODULE.resolve("selftest").resolve("tests"), "test_p416");
    }

    @Test
    void p417RunnerOptionTests() throws Exception {
        unittest(MODULE.resolve("selftest").resolve("tests"), "test_p417");
    }

    @Test
    void readsModeRunnerTests() throws Exception {
        unittest(MODULE.resolve("selftest").resolve("tests"), "test_p7_runner");
    }
}
