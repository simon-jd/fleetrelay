package dev.fleetrelay.runtime;

import java.lang.invoke.MethodHandles;
import java.lang.invoke.VarHandle;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.locks.LockSupport;

/**
 * Go {@code context.Context} tree: cancel, deadline, cause, and {@link #call}.
 * {@link #background()} never becomes done. Locks are not held across a park or a join.
 */
public final class Ctx {

    public static final CanceledException CANCELED = new CanceledException(null);
    public static final DeadlineExceededException DEADLINE_EXCEEDED = new DeadlineExceededException(null);

    /** Test seam: runs on the call worker before the entry check. Production leaves this null. */
    static volatile Runnable beforeCallTask;

    private static final Ctx SYSTEM_BACKGROUND = new Ctx(Node.background(SystemClock.INSTANCE));

    private final Node node;

    private Ctx(Node node) {
        this.node = node;
    }

    public static Ctx background() {
        return SYSTEM_BACKGROUND;
    }

    public static Ctx background(GoClock clock) {
        if (clock == SystemClock.INSTANCE) {
            return SYSTEM_BACKGROUND;
        }
        return new Ctx(Node.background(clock));
    }

    public Ctx withCancel() {
        return new Ctx(node.derive(null));
    }

    public Ctx withTimeout(Duration timeout) {
        if (timeout.isNegative() || timeout.isZero()) {
            return new Ctx(node.deriveImmediateDeadline());
        }
        long nanos;
        try {
            nanos = timeout.toNanos();
        } catch (ArithmeticException overflow) {
            return withCancel();
        }
        long now = node.clock.nanoTime();
        long deadline;
        try {
            deadline = Math.addExact(now, nanos);
        } catch (ArithmeticException overflow) {
            return withCancel();
        }
        return withDeadline(deadline);
    }

    public Ctx withDeadline(long deadlineNanos) {
        Long parentDeadline = node.earliestDeadline();
        if (parentDeadline != null && parentDeadline - deadlineNanos < 0) {
            return withCancel();
        }
        return new Ctx(node.derive(deadlineNanos));
    }

    public Throwable err() {
        return node.err();
    }

    public Throwable cause() {
        Reason reason = node.reason();
        return reason == null ? null : reason.cause;
    }

    public boolean isDone() {
        return err() != null;
    }

    public void cancel() {
        node.finish(CANCELED, CANCELED);
    }

    public void cancel(Throwable cause) {
        if (cause == null) {
            cancel();
            return;
        }
        node.finish(CANCELED, cause);
    }

    /**
     * Parks until this context is done, the budget elapses, or the caller is interrupted.
     * Returns true when done. On interrupt, restores the flag and throws.
     */
    public boolean awaitDone(Duration budget) throws InterruptedException {
        if (Thread.interrupted()) {
            Thread.currentThread().interrupt();
            throw new InterruptedException();
        }
        if (err() != null) {
            return true;
        }
        long budgetNanos = budget.toNanos();
        long start = System.nanoTime();
        Thread self = Thread.currentThread();
        if (node.trackWaiter(self)) {
            return true;
        }
        try {
            while (err() == null) {
                long remaining = budgetNanos - (System.nanoTime() - start);
                if (remaining <= 0) {
                    return false;
                }
                LockSupport.parkNanos(remaining);
                if (Thread.interrupted()) {
                    Thread.currentThread().interrupt();
                    throw new InterruptedException();
                }
            }
            return true;
        } finally {
            node.untrackWaiter(self);
        }
    }

    public void addListener(Runnable listener) {
        node.addListener(listener);
    }

    void removeListener(Runnable listener) {
        node.removeListener(listener);
    }

    GoClock clock() {
        return node.clock;
    }

    /**
     * Runs {@code task} on a fresh virtual thread named {@code ctx-call} and joins it.
     * The worker watches a private child, so a caller interrupt does not cancel this node.
     * The task does not see the caller's {@link ThreadLocal} state. Begin transactional or
     * request-scoped work inside the task. Interrupting a virtual thread blocked in socket I/O
     * closes the socket, so a cancelled call loses that connection and the pool must discard it.
     */
    public <T> T call(Callable<T> task) {
        Node child = node.derive(null);
        boolean restoreInterrupt = false;
        try {
            if (err() != null) {
                throw (RuntimeException) err();
            }
            if (Thread.interrupted()) {
                restoreInterrupt = true;
                child.finish(CANCELED, CANCELED);
                throw new CanceledException(null);
            }
            Box<T> box = new Box<>();
            Thread worker = Thread.ofVirtual().name("ctx-call").unstarted(() -> box.run(child, task));
            child.addListener(() -> worker.interrupt());
            if (child.err() != null) {
                if (err() != null) {
                    throw (RuntimeException) err();
                }
                throw new CanceledException(null);
            }
            worker.start();
            boolean interruptedJoin = false;
            while (worker.isAlive()) {
                try {
                    worker.join();
                } catch (InterruptedException interrupted) {
                    interruptedJoin = true;
                    child.finish(CANCELED, CANCELED);
                }
            }
            if (interruptedJoin) {
                restoreInterrupt = true;
                throw new CanceledException(box.thrown);
            }
            if (box.notEntered) {
                if (err() != null) {
                    throw (RuntimeException) err();
                }
                throw new CanceledException(null);
            }
            if (box.thrown != null) {
                if (err() != null) {
                    if (err() == DEADLINE_EXCEEDED) {
                        throw new DeadlineExceededException(box.thrown);
                    }
                    throw new CanceledException(box.thrown);
                }
                if (box.thrown instanceof RuntimeException runtime) {
                    throw runtime;
                }
                if (box.thrown instanceof Error error) {
                    throw error;
                }
                throw new IllegalStateException(box.thrown);
            }
            return box.value;
        } finally {
            child.finish(CANCELED, CANCELED);
            if (restoreInterrupt) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private static final class Box<T> {
        private boolean notEntered;
        private T value;
        private Throwable thrown;

        private void run(Node child, Callable<T> task) {
            Runnable hook = beforeCallTask;
            if (hook != null) {
                hook.run();
            }
            if (child.err() != null) {
                notEntered = true;
                return;
            }
            try {
                value = task.call();
            } catch (Throwable thrown) {
                this.thrown = thrown;
            }
        }
    }

    private static final class Reason {
        private final Throwable err;
        private final Throwable cause;

        private Reason(Throwable err, Throwable cause) {
            this.err = err;
            this.cause = cause;
        }
    }

    private static final class Node {
        private static final VarHandle REASON;

        static {
            try {
                REASON = MethodHandles.lookup().findVarHandle(Node.class, "reason", Reason.class);
            } catch (ReflectiveOperationException failure) {
                throw new ExceptionInInitializerError(failure);
            }
        }

        private final Node parent;
        private final GoClock clock;
        private final boolean background;
        private final Long ownDeadline;
        private volatile Reason reason;
        private final Object childrenLock = new Object();
        private final List<Node> children = new ArrayList<>();
        private final List<Runnable> listeners = new ArrayList<>();
        private final List<Thread> waiters = new ArrayList<>();
        private GoClock.ClockTask timer;

        private Node(Node parent, GoClock clock, boolean background, Long ownDeadline) {
            this.parent = parent;
            this.clock = clock;
            this.background = background;
            this.ownDeadline = ownDeadline;
        }

        private static Node background(GoClock clock) {
            return new Node(null, clock, true, null);
        }

        private Node derive(Long deadline) {
            Node child = new Node(this, clock, false, deadline);
            propagate(this, child);
            if (child.reason == null && deadline != null && due(deadline, clock.nanoTime())) {
                child.finish(DEADLINE_EXCEEDED, DEADLINE_EXCEEDED);
            }
            if (child.reason == null && deadline != null) {
                long deadlineNanos = deadline;
                GoClock.ClockTask task = clock.schedule(deadlineNanos,
                        () -> child.finish(DEADLINE_EXCEEDED, DEADLINE_EXCEEDED));
                synchronized (child.childrenLock) {
                    if (child.reason != null) {
                        task.cancel();
                    } else {
                        child.timer = task;
                    }
                }
            }
            return child;
        }

        private Node deriveImmediateDeadline() {
            Node child = new Node(this, clock, false, null);
            propagate(this, child);
            child.finish(DEADLINE_EXCEEDED, DEADLINE_EXCEEDED);
            return child;
        }

        private Throwable err() {
            Reason current = reason;
            if (current != null) {
                return current.err;
            }
            long now = clock.nanoTime();
            for (Node currentNode = this; currentNode != null; currentNode = currentNode.parent) {
                if (currentNode.ownDeadline != null && due(currentNode.ownDeadline, now)) {
                    currentNode.finish(DEADLINE_EXCEEDED, DEADLINE_EXCEEDED);
                    break;
                }
            }
            current = reason;
            return current == null ? null : current.err;
        }

        private Reason reason() {
            err();
            return reason;
        }

        private Long earliestDeadline() {
            Long best = null;
            for (Node current = this; current != null; current = current.parent) {
                if (current.ownDeadline == null) {
                    continue;
                }
                if (best == null || current.ownDeadline - best < 0) {
                    best = current.ownDeadline;
                }
            }
            return best;
        }

        private void finish(Throwable errSentinel, Throwable causeValue) {
            List<Runnable> deferred = new ArrayList<>();
            finishTree(errSentinel, causeValue, deferred);
            Throwable first = null;
            for (Runnable listener : deferred) {
                try {
                    listener.run();
                } catch (Throwable thrown) {
                    if (first == null) {
                        first = thrown;
                    } else {
                        first.addSuppressed(thrown);
                    }
                }
            }
            if (first instanceof RuntimeException runtime) {
                throw runtime;
            }
            if (first instanceof Error error) {
                throw error;
            }
        }

        /**
         * Publishes the reason, finishes the copied tree, and unparks before any listener runs.
         * A listener throw must not leave a sibling unfinished or a waiter parked.
         */
        private void finishTree(Throwable errSentinel, Throwable causeValue, List<Runnable> deferred) {
            if (background) {
                return;
            }
            Reason next = new Reason(errSentinel, causeValue);
            if (!REASON.compareAndSet(this, null, next)) {
                return;
            }
            List<Node> kids;
            List<Runnable> toRun;
            List<Thread> toWake;
            GoClock.ClockTask armed;
            synchronized (childrenLock) {
                kids = new ArrayList<>(children);
                children.clear();
                toRun = new ArrayList<>(listeners);
                listeners.clear();
                toWake = new ArrayList<>(waiters);
                waiters.clear();
                armed = timer;
                timer = null;
            }
            if (armed != null) {
                armed.cancel();
            }
            detach();
            for (Node kid : kids) {
                kid.finishTree(errSentinel, causeValue, deferred);
            }
            for (Thread waiter : toWake) {
                LockSupport.unpark(waiter);
            }
            deferred.addAll(toRun);
        }

        private void detach() {
            Node owner = parent;
            if (owner == null || owner.background) {
                return;
            }
            synchronized (owner.childrenLock) {
                owner.children.remove(this);
            }
        }

        private void addListener(Runnable listener) {
            err();
            boolean runNow = false;
            synchronized (childrenLock) {
                if (reason != null) {
                    runNow = true;
                } else {
                    listeners.add(listener);
                }
            }
            if (runNow) {
                listener.run();
            }
        }

        private void removeListener(Runnable listener) {
            synchronized (childrenLock) {
                listeners.remove(listener);
            }
        }

        /** @return true when the context is already done and the caller must not park */
        private boolean trackWaiter(Thread thread) {
            synchronized (childrenLock) {
                if (reason != null) {
                    return true;
                }
                waiters.add(thread);
                return false;
            }
        }

        private void untrackWaiter(Thread thread) {
            synchronized (childrenLock) {
                waiters.remove(thread);
            }
        }
    }

    private static void propagate(Node parent, Node child) {
        if (parent.background) {
            return;
        }
        Reason existing = parent.reason;
        if (existing != null) {
            child.finish(existing.err, existing.cause);
            return;
        }
        synchronized (parent.childrenLock) {
            parent.children.add(child);
        }
        // Recheck after insert. A cancel that copied the child list before this insert
        // has already published its reason; this child must still be finished.
        Reason reason = parent.reason;
        if (reason != null) {
            child.detach();
            child.finish(reason.err, reason.cause);
        }
    }

    static boolean due(long deadline, long now) {
        long remaining = deadline - now;
        return remaining <= 0;
    }
}
