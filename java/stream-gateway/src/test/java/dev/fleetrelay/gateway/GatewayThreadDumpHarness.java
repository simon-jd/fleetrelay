package dev.fleetrelay.gateway;

import com.sun.management.HotSpotDiagnosticMXBean;
import java.lang.management.ManagementFactory;
import java.nio.file.Files;
import java.nio.file.Path;

/**
 * Test-only entry point for a child JVM: starts {@link GatewayApplication} and, each time the test creates the trigger
 * file ({@code -Dharness.trigger}), writes a JSON thread dump of this JVM (virtual threads included) to
 * {@code -Dharness.dump}, then {@code <dump>.done}, and deletes the trigger. The dump is taken by the JVM itself, so it
 * holds exactly one gateway instance and starts no other process (no jcmd, which would count against the pids limit).
 */
public final class GatewayThreadDumpHarness {

    private GatewayThreadDumpHarness() {}

    public static void main(String[] args) throws Exception {
        Path trigger = Path.of(System.getProperty("harness.trigger")).toAbsolutePath();
        Path dump = Path.of(System.getProperty("harness.dump")).toAbsolutePath();
        HotSpotDiagnosticMXBean bean = ManagementFactory.getPlatformMXBean(HotSpotDiagnosticMXBean.class);
        Thread.ofPlatform().daemon().name("harness-dump").start(() -> {
            try {
                for (;;) {
                    if (Files.exists(trigger)) {
                        Files.deleteIfExists(dump);
                        bean.dumpThreads(dump.toString(), HotSpotDiagnosticMXBean.ThreadDumpFormat.JSON);
                        Files.writeString(Path.of(dump + ".done"), "");
                        Files.delete(trigger);
                    }
                    Thread.sleep(20);
                }
            } catch (Exception e) {
                e.printStackTrace();
            }
        });
        GatewayApplication.main(args);
    }
}
