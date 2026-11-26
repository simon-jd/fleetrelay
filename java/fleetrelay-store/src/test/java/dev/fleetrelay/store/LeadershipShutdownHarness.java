package dev.fleetrelay.store;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Go's cancel, wait, release order for a failed leadership check. The worker is a virtual thread blocked on a flag.
 * A second thread, not the leadership daemon, calls {@link DispatcherLeadership#check()}. On any exception that thread
 * records {@code cancel} and wakes the worker. {@code beforeClose} then runs while the lock is still held, and only
 * then does {@link DispatcherLeadership#close()} run.
 */
final class LeadershipShutdownHarness {

    record Outcome(List<String> events, long checkNanos) {}

    private LeadershipShutdownHarness() {}

    static Outcome onFailedCheck(DispatcherLeadership leader, Runnable beforeClose) throws InterruptedException {
        List<String> events = new ArrayList<>();
        AtomicBoolean failed = new AtomicBoolean();
        Thread worker = Thread.ofVirtual().start(() -> {
            while (!failed.get()) {
                Thread.onSpinWait();
            }
            synchronized (events) {
                events.add("worker-returned");
            }
        });
        long[] nanos = new long[1];
        Thread checker = new Thread(() -> {
            long start = System.nanoTime();
            try {
                leader.check();
            } catch (Throwable ignored) {
                nanos[0] = System.nanoTime() - start;
                synchronized (events) {
                    events.add("cancel");
                }
                failed.set(true);
            }
        });
        checker.start();
        checker.join();
        long wait = System.nanoTime() + 5_000_000_000L;
        while (true) {
            synchronized (events) {
                if (events.contains("worker-returned")) {
                    break;
                }
            }
            if (System.nanoTime() > wait) {
                throw new AssertionError("worker did not return: " + events);
            }
            Thread.onSpinWait();
        }
        worker.join();
        beforeClose.run();
        leader.close();
        synchronized (events) {
            events.add("close");
            return new Outcome(List.copyOf(events), nanos[0]);
        }
    }
}
