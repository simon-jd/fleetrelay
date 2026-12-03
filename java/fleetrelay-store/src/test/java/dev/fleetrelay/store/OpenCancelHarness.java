package dev.fleetrelay.store;

import com.sun.management.HotSpotDiagnosticMXBean;
import dev.fleetrelay.runtime.CanceledException;
import dev.fleetrelay.runtime.Ctx;
import java.lang.management.ManagementFactory;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Child JVM for {@link OpenCancelIT}. Opens the store on {@code DATABASE_URL} inside a cancellable context, then
 * waits for one stdin byte before cancelling. After the join it dumps threads, prints a live acknowledgement, and
 * waits for a second byte before exiting.
 */
public final class OpenCancelHarness {

    private OpenCancelHarness() {}

    public static void main(String[] args) throws Exception {
        Ctx signal = Ctx.background().withCancel();
        AtomicReference<Throwable> failure = new AtomicReference<>();
        Thread caller = Thread.ofPlatform().start(() -> {
            try (PostgresStore store = signal.call(() -> {
                try {
                    return PostgresStore.open(System.getenv("DATABASE_URL"));
                } finally {
                    System.out.println("opener interrupted=" + Thread.currentThread().isInterrupted());
                }
            })) {
                failure.set(new AssertionError("unexpected open"));
                store.ping();
            } catch (Throwable expected) {
                failure.set(expected);
            }
        });
        if (System.in.read() != 1) {
            throw new AssertionError("signal command");
        }
        long start = System.nanoTime();
        signal.cancel();
        if (!caller.join(Duration.ofSeconds(5))) {
            throw new AssertionError("join timed out");
        }
        System.out.printf("joined in %d ms, outcome=%s%n", (System.nanoTime() - start) / 1_000_000L, failure.get());
        if (!(failure.get() instanceof CanceledException)) {
            throw new AssertionError(failure.get());
        }
        if (System.nanoTime() - start >= 1_500_000_000L) {
            throw new AssertionError("slow cancellation");
        }
        Thread.sleep(1800);
        ManagementFactory.getPlatformMXBean(HotSpotDiagnosticMXBean.class)
                .dumpThreads(args[0], HotSpotDiagnosticMXBean.ThreadDumpFormat.TEXT_PLAIN);
        System.out.printf("connector tasks=%d, holder tokens=%d%n", PgConnectExecutor.RUNNING.get(),
                PgTransportFactory.registered());
        System.out.println("JVM-LIVE-ACK");
        System.out.flush();
        if (System.in.read() != 2) {
            throw new AssertionError("peer-not-confirmed");
        }
    }
}
