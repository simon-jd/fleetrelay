package dev.fleetrelay.store;

import com.sun.management.HotSpotDiagnosticMXBean;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.nio.file.Files;
import java.nio.file.Path;

/** Counts named threads, including virtual threads, from a HotSpot text dump. */
final class WorkerCount {

    private WorkerCount() {}

    static int named(String name) throws IOException {
        // dumpThreads refuses an existing file, so the dump path itself is not created first.
        Path directory = Files.createTempDirectory("fleetrelay-threads");
        Path dump = directory.resolve("threads.txt");
        try {
            ManagementFactory.getPlatformMXBean(HotSpotDiagnosticMXBean.class)
                    .dumpThreads(dump.toString(), HotSpotDiagnosticMXBean.ThreadDumpFormat.TEXT_PLAIN);
            int count = 0;
            String needle = "\"" + name + "\"";
            for (String line : Files.readAllLines(dump)) {
                if (line.contains(needle)) {
                    count++;
                }
            }
            return count;
        } finally {
            Files.deleteIfExists(dump);
            Files.deleteIfExists(directory);
        }
    }
}
