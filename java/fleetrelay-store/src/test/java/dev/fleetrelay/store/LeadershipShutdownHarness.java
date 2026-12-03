package dev.fleetrelay.store;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Go's cancel, wait, release order for a failed leadership check. The worker is a virtual thread blocked on a flag.
 * A second thread, not the leadership daemon, calls {@link DispatcherLeadership#check()}. On any exception that thread
 * records {@code cancel} and wakes the worker. {@code beforeClose} then runs while the lock is still held, and only
 * then does {@link DispatcherLeadership#close()} run. A check that does not return within {@link #CHECK_JOIN}, or a
 * worker that does not return within {@link #WORKER_JOIN}, fails the test instead of hanging the build.
 */
final class LeadershipShutdownHarness {

    record Outcome(List<String> events, long checkNanos) {}

    static final java.time.Duration CHECK_JOIN = java.time.Duration.ofSeconds(10);
    static final java.time.Duration WORKER_JOIN = java.time.Duration.ofSeconds(5);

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
        checker.setDaemon(true);
        checker.start();
        if (!checker.join(CHECK_JOIN)) {
            failed.set(true);
            checker.interrupt();
            throw new AssertionError("leadership check did not return within " + CHECK_JOIN);
        }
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
        if (!worker.join(WORKER_JOIN)) {
            worker.interrupt();
            throw new AssertionError("worker did not finish within " + WORKER_JOIN);
        }
        beforeClose.run();
        leader.close();
        synchronized (events) {
            events.add("close");
            return new Outcome(List.copyOf(events), nanos[0]);
        }
    }
}
