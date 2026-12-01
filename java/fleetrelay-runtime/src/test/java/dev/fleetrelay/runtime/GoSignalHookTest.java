package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.fail;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

@Timeout(40)
class GoSignalHookTest {

    @Test
    void sigtermExitsZeroAfterRelease() throws Exception {
        assertSignal("TERM", "terminated signal received");
    }

    @Test
    void sigintExitsZeroAfterRelease() throws Exception {
        assertSignal("INT", "interrupt signal received");
    }

    @Test
    void stopPlainCancelsAndIsIdempotent() {
        GoSignal.Handle handle = GoSignal.notifyContext(Ctx.background());
        try {
            assertTrue(handle.ctx().err() == null);
            handle.stop();
            assertEquals(Ctx.CANCELED, handle.ctx().err());
            assertEquals(Ctx.CANCELED, handle.ctx().cause());
            handle.stop();
            assertEquals(Ctx.CANCELED, handle.ctx().cause());
        } finally {
            handle.stop();
        }
    }

    private static void assertSignal(String name, String cause) throws Exception {
        // Process.destroy() closes the child's pipes on this JDK, so the markers after "ready"
        // never reach a concurrent reader. Redirect to files and keep using destroy() for SIGTERM.
        Path dir = GoHttpGoldenTest.repo().resolve("java/fleetrelay-runtime/target/diagnostics");
        Files.createDirectories(dir);
        Path outFile = dir.resolve("gosignal-" + name + ".out");
        Path errFile = dir.resolve("gosignal-" + name + ".err");
        Files.deleteIfExists(outFile);
        Files.deleteIfExists(errFile);
        String java = System.getProperty("java.home") + "/bin/java";
        Process process = new ProcessBuilder(
                        java, "-cp", System.getProperty("java.class.path"), GoSignalHookMain.class.getName())
                .redirectOutput(outFile.toFile())
                .redirectError(errFile.toFile())
                .start();
        try {
            long readyDeadline = System.nanoTime() + 10_000_000_000L;
            String readyText = "";
            while (System.nanoTime() < readyDeadline) {
                if (Files.isRegularFile(outFile)) {
                    readyText = Files.readString(outFile);
                    if (readyText.contains("inherited ignore")) {
                        process.destroyForcibly();
                        process.waitFor(5, TimeUnit.SECONDS);
                        fail("inherited ignore: stdout=" + readyText + " stderr=" + read(errFile));
                    }
                    if (readyText.contains("ready")) {
                        break;
                    }
                }
                if (!process.isAlive()) {
                    break;
                }
                Thread.sleep(10);
            }
            if (!readyText.contains("ready")) {
                process.destroyForcibly();
                process.waitFor(5, TimeUnit.SECONDS);
                fail("child did not become ready, status=" + process.exitValue() + " stdout=" + readyText
                        + " stderr=" + read(errFile));
            }
            if ("INT".equals(name)) {
                signalInt(process.pid());
                Thread.sleep(100);
                signalInt(process.pid());
            } else {
                process.destroy();
                Thread.sleep(100);
                process.destroy();
            }
            if (!process.waitFor(15, TimeUnit.SECONDS)) {
                process.destroyForcibly();
                process.waitFor(5, TimeUnit.SECONDS);
                fail("child timed out after " + name + " stderr=" + read(errFile) + " stdout=" + read(outFile));
            }
            String text = read(outFile);
            String errors = read(errFile);
            int status = process.exitValue();
            assertEquals(0, status, "stdout=" + text + " stderr=" + errors);
            assertTrue(text.contains("previous TERM "), text);
            assertTrue(text.contains("previous INT "), text);
            assertTrue(!text.contains("SIG_IGN"), text);
            int worker = text.indexOf("worker-exit");
            int release = text.indexOf("release");
            assertTrue(text.contains(cause), text);
            assertTrue(worker >= 0 && release > worker, text);
        } finally {
            if (process.isAlive()) {
                process.destroyForcibly();
            }
        }
    }

    private static String read(Path path) throws Exception {
        return Files.isRegularFile(path) ? Files.readString(path) : "";
    }

    private static void signalInt(long pid) throws Exception {
        Process kill = new ProcessBuilder("kill", "-INT", Long.toString(pid)).start();
        kill.waitFor(5, TimeUnit.SECONDS);
    }

}
