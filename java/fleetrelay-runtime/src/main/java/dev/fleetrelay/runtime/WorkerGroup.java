package dev.fleetrelay.runtime;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Cancel, join every accepted worker, then run release once.
 * The group cancels a private child of the parent, never the parent itself.
 * The membership lock is not held across cancel, join, or release.
 * This group is for a bounded set of long-lived workers. Finished threads stay in the membership
 * until shutdown, and the from-worker check walks that list. Do not use it for per-command or
 * per-session work.
 */
public final class WorkerGroup {

    private enum State {
        OPEN,
        SHUTTING_DOWN
    }

    private final Ctx groupCtx;
    private final Runnable release;
    private final Object membershipLock = new Object();
    private final List<Thread> members = new ArrayList<>();
    private final CopyOnWriteArrayList<Thread> workerThreads = new CopyOnWriteArrayList<>();
    private State state = State.OPEN;
    private final AtomicReference<Throwable> failure = new AtomicReference<>();
    private final CountDownLatch finished = new CountDownLatch(1);
    private volatile List<Thread> joinedSnapshot = List.of();
    /** Published before {@link #finished} opens. Null when shutdown returns normally. */
    private volatile Throwable outcome;

    private WorkerGroup(Ctx groupCtx, Runnable release) {
        this.groupCtx = groupCtx;
        this.release = release;
    }

    public static WorkerGroup start(Ctx parent, Runnable release) {
        return new WorkerGroup(parent.withCancel(), release);
    }

    public Ctx ctx() {
        return groupCtx;
    }

    /** Threads the leading {@link #shutdown} joined. Empty before that shutdown releases. */
    public List<Thread> joinedSnapshot() {
        return joinedSnapshot;
    }

    public void worker(String name, Runnable body) {
        Thread thread = Thread.ofVirtual().name(name).unstarted(() -> runBody(body));
        synchronized (membershipLock) {
            if (state != State.OPEN) {
                throw new IllegalStateException("worker group is shut down");
            }
            members.add(thread);
            workerThreads.add(thread);
            thread.start();
        }
    }

    private void runBody(Runnable body) {
        try {
            body.run();
        } catch (Throwable thrown) {
            if (failure.compareAndSet(null, thrown)) {
                groupCtx.cancel(thrown);
            }
        }
    }

    public void shutdown() {
        if (workerThreads.contains(Thread.currentThread())) {
            throw new IllegalStateException("shutdown from worker");
        }
        List<Thread> snapshot;
        boolean leader;
        synchronized (membershipLock) {
            if (state == State.OPEN) {
                state = State.SHUTTING_DOWN;
                snapshot = List.copyOf(members);
                leader = true;
            } else {
                snapshot = null;
                leader = false;
            }
        }
        if (!leader) {
            boolean interrupted = false;
            while (finished.getCount() > 0) {
                try {
                    finished.await();
                } catch (InterruptedException interruptedWait) {
                    interrupted = true;
                }
            }
            if (interrupted) {
                Thread.currentThread().interrupt();
            }
            rethrow(outcome);
            return;
        }
        joinedSnapshot = snapshot;
        boolean interrupted = false;
        groupCtx.cancel();
        for (Thread thread : snapshot) {
            thread.interrupt();
        }
        for (Thread thread : snapshot) {
            while (thread.isAlive()) {
                try {
                    thread.join();
                } catch (InterruptedException interruptedJoin) {
                    interrupted = true;
                }
            }
        }
        Throwable releaseFailure = null;
        try {
            release.run();
        } catch (Throwable thrown) {
            releaseFailure = thrown;
        } finally {
            try {
                Throwable thrown = failure.get();
                if (thrown != null && releaseFailure != null) {
                    thrown.addSuppressed(releaseFailure);
                }
                Throwable toThrow = thrown != null ? thrown : releaseFailure;
                if (toThrow != null
                        && !(toThrow instanceof RuntimeException)
                        && !(toThrow instanceof Error)) {
                    toThrow = new IllegalStateException(toThrow);
                }
                outcome = toThrow;
            } finally {
                finished.countDown();
                if (interrupted) {
                    Thread.currentThread().interrupt();
                }
            }
        }
        rethrow(outcome);
    }

    private static void rethrow(Throwable toThrow) {
        if (toThrow instanceof RuntimeException runtime) {
            throw runtime;
        }
        if (toThrow instanceof Error error) {
            throw error;
        }
        if (toThrow != null) {
            throw new IllegalStateException(toThrow);
        }
    }
}
