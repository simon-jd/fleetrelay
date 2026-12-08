// Positive-control fixture for virtual-thread pinning (java/perf/pincontrol runs it; generate.py compiles it with
// --release 21 into pincontrol.jar). Three cases run one after the other in one JVM, each in its own time window,
// and the program prints one line per case: "frj-pincontrol " followed by a JSON object.
//
//   monitor-park   three virtual threads each sleep for PARK ms while holding their own synchronized monitor
//                  (Java 21 pins the carrier; Java 24 and later unmount the virtual thread);
//   class-init     three virtual threads each run a class initializer that sleeps for PARK ms (pinned on every JDK
//                  version: a virtual thread cannot unmount while a class initializer is on its stack);
//   monitor-entry  a platform thread holds a monitor and sleeps for 4 x PARK ms; meanwhile parallelism + 2 virtual
//                  threads try to enter that monitor and, 20 ms later, one probe virtual thread is started. Java 21
//                  does not report a blocked monitor entry as a pinned event, but each blocked entry keeps its
//                  carrier, so the probe waits; the line gives the carrier counts before, at peak and after, the
//                  carrier names the case's virtual threads ran on, and the probe's delay.
//
// Each pinned park calls Thread.sleep directly in the case's own method or class initializer, so the first stack frame
// outside the JDK names the case; the virtual threads are named after their case (monitor-park-0, class-init-1, ...).
//
// Usage: java -jar pincontrol.jar [PARK_MS]   (default 50)
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.ConcurrentSkipListSet;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

public final class PinControl {
    static final String PREFIX = "frj-pincontrol ";
    static final long GAP_MS = 200;
    static long park = 50;

    static final class Init1 {
        static {
            try {
                Thread.sleep(park);
            } catch (InterruptedException e) {
                throw new IllegalStateException(e);
            }
        }

        static void touch() {
        }
    }

    static final class Init2 {
        static {
            try {
                Thread.sleep(park);
            } catch (InterruptedException e) {
                throw new IllegalStateException(e);
            }
        }

        static void touch() {
        }
    }

    static final class Init3 {
        static {
            try {
                Thread.sleep(park);
            } catch (InterruptedException e) {
                throw new IllegalStateException(e);
            }
        }

        static void touch() {
        }
    }

    public static void main(String[] args) throws Exception {
        park = args.length > 0 ? Long.parseLong(args[0]) : 50;
        if (park < 1 || park > 1000) {
            throw new IllegalArgumentException("PARK_MS must be from 1 to 1000");
        }
        System.out.println(PREFIX + "{\"fixture\":\"pincontrol\",\"java_runtime_version\":"
                + quote(System.getProperty("java.runtime.version")) + ",\"java_vm_name\":"
                + quote(System.getProperty("java.vm.name")) + ",\"available_processors\":"
                + Runtime.getRuntime().availableProcessors() + ",\"parallelism_property\":"
                + quote(System.getProperty("jdk.virtualThreadScheduler.parallelism")) + ",\"park_ms\":" + park + "}");
        Thread.sleep(GAP_MS);
        monitorPark();
        Thread.sleep(GAP_MS);
        classInit();
        Thread.sleep(GAP_MS);
        monitorEntry();
        Thread.sleep(GAP_MS);
        System.out.println(PREFIX + "{\"done\":true}");
    }

    static void monitorPark() throws InterruptedException {
        Set<String> carriers = new ConcurrentSkipListSet<>();
        long start = epochNanos();
        List<Thread> threads = new ArrayList<>();
        for (int i = 0; i < 3; i++) {
            Object lock = new Object();
            threads.add(Thread.ofVirtual().name("monitor-park-" + i).start(() -> parkHoldingMonitor(lock, carriers)));
        }
        for (Thread t : threads) {
            t.join();
        }
        long end = epochNanos();
        System.out.println(PREFIX + "{\"case\":\"monitor-park\",\"start_epoch_ns\":" + start + ",\"end_epoch_ns\":" + end
                + ",\"threads\":3,\"observed_carriers\":" + names(carriers) + "}");
    }

    static void parkHoldingMonitor(Object lock, Set<String> carriers) {
        synchronized (lock) {
            carriers.add(carrierName());
            try {
                Thread.sleep(park);
            } catch (InterruptedException e) {
                throw new IllegalStateException(e);
            }
        }
    }

    static void classInit() throws InterruptedException {
        Set<String> carriers = new ConcurrentSkipListSet<>();
        long start = epochNanos();
        Runnable[] touches = {Init1::touch, Init2::touch, Init3::touch};
        List<Thread> threads = new ArrayList<>();
        for (int i = 0; i < touches.length; i++) {
            Runnable touch = touches[i];
            threads.add(Thread.ofVirtual().name("class-init-" + i).start(() -> {
                carriers.add(carrierName());
                touch.run();
            }));
        }
        for (Thread t : threads) {
            t.join();
        }
        long end = epochNanos();
        System.out.println(PREFIX + "{\"case\":\"class-init\",\"start_epoch_ns\":" + start + ",\"end_epoch_ns\":" + end
                + ",\"threads\":3,\"observed_carriers\":" + names(carriers) + "}");
    }

    static void monitorEntry() throws InterruptedException {
        Object shared = new Object();
        Set<String> carriers = new ConcurrentSkipListSet<>();
        int parallelism = Integer.getInteger("jdk.virtualThreadScheduler.parallelism",
                Runtime.getRuntime().availableProcessors());
        int contenders = parallelism + 2;
        long hold = 4 * park;
        AtomicInteger peak = new AtomicInteger();
        AtomicLong probeDelay = new AtomicLong(-1);
        CountDownLatch held = new CountDownLatch(1);
        int before = carrierCount();
        peak.set(before);
        Thread sampler = Thread.ofPlatform().daemon().name("carrier-sampler").start(() -> {
            while (!Thread.currentThread().isInterrupted()) {
                peak.accumulateAndGet(carrierCount(), Math::max);
                try {
                    Thread.sleep(5);
                } catch (InterruptedException e) {
                    return;
                }
            }
        });
        long start = epochNanos();
        Thread holder = Thread.ofPlatform().name("monitor-holder").start(() -> {
            synchronized (shared) {
                held.countDown();
                sleep(hold);
            }
        });
        held.await();
        List<Thread> threads = new ArrayList<>();
        for (int i = 0; i < contenders; i++) {
            threads.add(Thread.ofVirtual().name("monitor-entry-" + i).start(() -> enterMonitor(shared, carriers)));
        }
        Thread.sleep(20);
        long probeStarted = System.nanoTime();
        Thread probe = Thread.ofVirtual().name("monitor-entry-probe").start(() -> {
            probeDelay.set(System.nanoTime() - probeStarted);
            carriers.add(carrierName());
        });
        holder.join();
        for (Thread t : threads) {
            t.join();
        }
        probe.join();
        long end = epochNanos();
        sampler.interrupt();
        sampler.join();
        int after = carrierCount();
        System.out.println(PREFIX + "{\"case\":\"monitor-entry\",\"start_epoch_ns\":" + start + ",\"end_epoch_ns\":" + end
                + ",\"threads\":" + (contenders + 1) + ",\"contenders\":" + contenders + ",\"hold_ms\":" + hold
                + ",\"parallelism\":" + parallelism + ",\"carriers_before\":" + before + ",\"carriers_peak\":"
                + peak.get() + ",\"carriers_after\":" + after + ",\"probe_delay_ms\":"
                + String.format(java.util.Locale.ROOT, "%.3f", probeDelay.get() / 1e6) + ",\"observed_carriers\":"
                + names(carriers) + "}");
    }

    static void enterMonitor(Object shared, Set<String> carriers) {
        carriers.add(carrierName());
        synchronized (shared) {
            carriers.add(carrierName());
        }
    }

    // Carrier threads are platform threads of class jdk.internal.misc.CarrierThread.
    static int carrierCount() {
        int n = 0;
        for (Map.Entry<Thread, StackTraceElement[]> e : Thread.getAllStackTraces().entrySet()) {
            if (e.getKey().getClass().getName().equals("jdk.internal.misc.CarrierThread")) {
                n++;
            }
        }
        return n;
    }

    // A mounted virtual thread's toString ends with "@<carrier name>".
    static String carrierName() {
        String text = Thread.currentThread().toString();
        int at = text.lastIndexOf('@');
        return at < 0 ? "(unknown)" : text.substring(at + 1);
    }

    static void sleep(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException e) {
            throw new IllegalStateException(e);
        }
    }

    static long epochNanos() {
        java.time.Instant now = java.time.Instant.now();
        return now.getEpochSecond() * 1_000_000_000L + now.getNano();
    }

    static String names(Set<String> set) {
        StringBuilder out = new StringBuilder("[");
        for (String name : new TreeSet<>(set)) {
            out.append(out.length() > 1 ? "," : "").append(quote(name));
        }
        return out.append(']').toString();
    }

    static String quote(String value) {
        if (value == null) {
            return "null";
        }
        StringBuilder out = new StringBuilder("\"");
        for (char c : value.toCharArray()) {
            if (c == '"' || c == '\\') {
                out.append('\\').append(c);
            } else if (c < 0x20) {
                out.append(String.format("\\u%04x", (int) c));
            } else {
                out.append(c);
            }
        }
        return out.append('"').toString();
    }
}
