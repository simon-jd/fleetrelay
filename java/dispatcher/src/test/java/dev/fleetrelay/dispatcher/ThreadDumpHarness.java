package dev.fleetrelay.dispatcher;

import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;

/**
 * Test-only main for a child dispatcher JVM: runs {@link DispatcherApplication#main} and, whenever the test drops
 * {@code dump.request} into the directory named by {@code -Dfleetrelay.test.dump-dir}, writes this JVM's JSON thread
 * dump to {@code dump.json} there, so the dump holds exactly one dispatcher and no external tool runs in the child.
 */
final class ThreadDumpHarness {

    static final String POLLER = "test-dump-poller";

    private ThreadDumpHarness() {}

    public static void main(String[] args) throws Exception {
        Path dir = Path.of(System.getProperty("fleetrelay.test.dump-dir"));
        if (Boolean.getBoolean("fleetrelay.dispatcher.listen-notify")) {
            ChildListenerWitness.install();
        }
        Thread.ofPlatform().daemon().name(POLLER).start(() -> poll(dir));
        DispatcherApplication.main(args);
    }

    private static void poll(Path dir) {
        Path request = dir.resolve("dump.request");
        Path partial = dir.resolve("dump.json.partial");
        Path done = dir.resolve("dump.json");
        for (;;) {
            try {
                Thread.sleep(20);
                if (Files.exists(request)) {
                    Files.deleteIfExists(partial);
                    ThreadInventory.dumpTo(partial);
                    Files.move(partial, done, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
                    Files.delete(request);
                }
            } catch (InterruptedException e) {
                return;
            } catch (Exception e) {
                e.printStackTrace();
            }
        }
    }
}
