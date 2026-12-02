package dev.fleetrelay.gateway.support;

import com.sun.management.HotSpotDiagnosticMXBean;
import dev.fleetrelay.core.json.GoJson;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.lang.management.ManagementFactory;
import java.nio.file.Files;
import java.nio.file.Path;
import tools.jackson.databind.JsonNode;

/**
 * Live threads, virtual threads included, whose stack holds a given frame. {@link Thread#getAllStackTraces()} lists
 * platform threads only, so this reads the JVM's JSON thread dump, which lists virtual threads too.
 */
public final class ThreadFrames {

    private ThreadFrames() {}

    /**
     * Threads with at least one frame that contains one of {@code frames}, for example
     * {@code "dev.fleetrelay.runtime.CloseWatch."} for any method of that class or
     * {@code "ConnectService$Session.cleanup("} for one method.
     */
    public static int count(String... frames) {
        Path directory = null;
        try {
            directory = Files.createTempDirectory("thread-frames");
            Path dump = directory.resolve("threads.json");
            ManagementFactory.getPlatformMXBean(HotSpotDiagnosticMXBean.class)
                    .dumpThreads(dump.toString(), HotSpotDiagnosticMXBean.ThreadDumpFormat.JSON);
            JsonNode root = GoJson.mapper().readTree(Files.readString(dump));
            int found = 0;
            for (JsonNode container : root.path("threadDump").path("threadContainers")) {
                for (JsonNode thread : container.path("threads")) {
                    if (holds(thread.path("stack"), frames)) {
                        found++;
                    }
                }
            }
            return found;
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        } finally {
            if (directory != null) {
                try {
                    Files.deleteIfExists(directory.resolve("threads.json"));
                    Files.deleteIfExists(directory);
                } catch (IOException ignored) {
                    // A temp file left behind does not change the count.
                }
            }
        }
    }

    private static boolean holds(JsonNode stack, String[] frames) {
        for (JsonNode frame : stack) {
            String text = frame.asString();
            for (String wanted : frames) {
                if (text.contains(wanted)) {
                    return true;
                }
            }
        }
        return false;
    }
}
