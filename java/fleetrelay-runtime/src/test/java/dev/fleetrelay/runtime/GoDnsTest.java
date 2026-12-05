package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.fail;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * The JDK's hosts-file resolver ({@code -Djdk.net.hosts.file}, no DNS) in a fresh JVM. With
 * {@link GoDns#noNegativeCache()} a name that failed and was then added to the file resolves at once. Without the
 * call it still fails, which pins this JDK's 10 s negative cache: the security property is what changes the outcome.
 * A lookup before the call still fails afterwards, because the JDK reads the policy once.
 */
@Timeout(60)
class GoDnsTest {

    @Test
    void negativeCacheOffResolvesOnTheNextLookup() throws Exception {
        Map<String, String> out = run("with", "p320-with.invalid");
        assertEquals("UnknownHostException", out.get("first"), out.toString());
        assertEquals("127.0.0.1", out.get("second"), out.toString());
    }

    @Test
    void defaultNegativeCacheKeepsTheFailure() throws Exception {
        Map<String, String> out = run("without", "p320-without.invalid");
        assertEquals("UnknownHostException", out.get("first"), out.toString());
        assertEquals("UnknownHostException", out.get("second"), out.toString());
    }

    @Test
    void callAfterTheFirstLookupDoesNotApply() throws Exception {
        Map<String, String> out = run("late", "p320-late-prime.invalid", "p320-late.invalid");
        assertEquals("UnknownHostException", out.get("prime"), out.toString());
        assertEquals("UnknownHostException", out.get("first"), out.toString());
        assertEquals("UnknownHostException", out.get("second"), out.toString());
    }

    private static Map<String, String> run(String mode, String... names) throws Exception {
        Path hosts = Files.createTempFile("p320-hosts-", ".txt");
        Path dir = Path.of("target", "diagnostics");
        Files.createDirectories(dir);
        Path outFile = dir.resolve("godns-" + mode + ".out");
        Path errFile = dir.resolve("godns-" + mode + ".err");
        Files.deleteIfExists(outFile);
        Files.deleteIfExists(errFile);
        String java = Path.of(System.getProperty("java.home"), "bin", "java").toString();
        List<String> command = new ArrayList<>();
        command.add(java);
        command.add("-Djdk.net.hosts.file=" + hosts.toAbsolutePath());
        command.add("-cp");
        command.add(System.getProperty("java.class.path"));
        command.add(GoDnsMain.class.getName());
        command.add(mode);
        command.add(hosts.toAbsolutePath().toString());
        command.addAll(List.of(names));
        Process process = new ProcessBuilder(command)
                .redirectOutput(outFile.toFile())
                .redirectError(errFile.toFile())
                .start();
        try {
            if (!process.waitFor(20, TimeUnit.SECONDS)) {
                process.destroyForcibly();
                process.waitFor(5, TimeUnit.SECONDS);
                fail("child timed out mode=" + mode + " stdout=" + read(outFile) + " stderr=" + read(errFile));
            }
            String text = read(outFile);
            String errors = read(errFile);
            assertEquals(0, process.exitValue(), "stdout=" + text + " stderr=" + errors);
            assertTrue(text.contains("first="), text);
            return parse(text);
        } finally {
            if (process.isAlive()) {
                process.destroyForcibly();
            }
            Files.deleteIfExists(hosts);
        }
    }

    private static Map<String, String> parse(String text) {
        Map<String, String> fields = new HashMap<>();
        for (String line : text.split("\n", -1)) {
            int eq = line.indexOf('=');
            if (eq > 0) {
                fields.put(line.substring(0, eq), line.substring(eq + 1).trim());
            }
        }
        return fields;
    }

    private static String read(Path path) throws Exception {
        return Files.isRegularFile(path) ? Files.readString(path) : "";
    }
}
